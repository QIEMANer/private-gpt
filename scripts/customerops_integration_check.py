"""Verify PrivateGPT can discover and call the CustomerOps MCP service."""

import asyncio
import os

from private_gpt.server.mcp.config import McpServerConfig, McpServerToolConfig
from private_gpt.server.mcp.mcp_service import McpClient

AGENT_TOOL_NAMES = {
    "get_customer",
    "get_ticket_history",
    "create_ticket",
    "update_ticket",
}


def _structured_result(result: object, operation: str) -> dict[str, object]:
    structured = getattr(result, "structured_content", None)
    if not isinstance(structured, dict):
        raise RuntimeError(f"{operation} returned no structured content")
    return structured


async def check_integration() -> None:
    url = os.environ.get("CUSTOMEROPS_MCP_URL", "http://127.0.0.1:18091/mcp")
    agent_token = os.environ["CUSTOMEROPS_AGENT_TOKEN"]
    admin_token = os.environ["CUSTOMEROPS_ADMIN_TOKEN"]
    config = McpServerConfig(
        name="customerops",
        url=url,
        authorization_token=agent_token,
        tool_configuration=McpServerToolConfig(
            enabled=True,
            allowed_tools=sorted(AGENT_TOOL_NAMES),
        ),
    )
    agent_client = McpClient(config)
    try:
        tools = await agent_client.list_tools()
        tool_names = {tool.name for tool in tools}
        if tool_names != AGENT_TOOL_NAMES:
            raise RuntimeError(f"Unexpected CustomerOps tools: {sorted(tool_names)}")

        result = await agent_client.call_tool(
            name="get_customer",
            arguments={"customer_id": "CUS-1001"},
        )
        structured = _structured_result(result, "get_customer")
        customer = structured.get("customer")
        if not isinstance(customer, dict) or customer.get("id") != "CUS-1001":
            raise RuntimeError(f"Unexpected customer lookup result: {structured}")

        staged = await agent_client.call_tool(
            name="create_ticket",
            arguments={
                "customer_id": "CUS-1002",
                "subject": "Integration check ticket",
                "description": "Verify the MCP approval and audit workflow end to end.",
                "priority": "high",
                "request_id": "customerops-smoke-create-0001",
                "requested_by": "integration-agent",
            },
        )
        staged_data = _structured_result(staged, "create_ticket")
        approval_token = staged_data.get("approval_token")
        if staged_data.get("status") != "approval_required" or not isinstance(
            approval_token, str
        ):
            raise RuntimeError(f"Unexpected staged ticket result: {staged_data}")

        history_before = await agent_client.call_tool(
            name="get_ticket_history",
            arguments={"customer_id": "CUS-1002"},
        )
        before_data = _structured_result(history_before, "get_ticket_history")
        if before_data.get("count") != 0:
            raise RuntimeError("Ticket was written before human approval")

        bypass_attempt = await agent_client.call_tool(
            name="approve_ticket_action",
            arguments={"approval_token": approval_token},
        )
        if not bypass_attempt.is_error:
            raise RuntimeError("Agent token bypassed the approval scope check")

        admin_client = McpClient(
            McpServerConfig(
                name="customerops-approval",
                url=url,
                authorization_token=admin_token,
                tool_configuration=McpServerToolConfig(
                    enabled=True,
                    allowed_tools=["approve_ticket_action"],
                ),
            )
        )
        try:
            admin_tools = await admin_client.list_tools()
            if [tool.name for tool in admin_tools] != ["approve_ticket_action"]:
                raise RuntimeError("Approval client did not isolate the write tool")
            approved = await admin_client.call_tool(
                name="approve_ticket_action",
                arguments={
                    "approval_token": approval_token,
                },
            )
            approved_data = _structured_result(approved, "approve_ticket_action")
            ticket = approved_data.get("ticket")
            if approved_data.get("status") != "completed" or not isinstance(
                ticket, dict
            ):
                raise RuntimeError(f"Unexpected approval result: {approved_data}")
            created_ticket_id = ticket.get("id")
        finally:
            await admin_client.close()

        history_after = await agent_client.call_tool(
            name="get_ticket_history",
            arguments={"customer_id": "CUS-1002"},
        )
        after_data = _structured_result(history_after, "get_ticket_history")
        items = after_data.get("items")
        if after_data.get("count") != 1 or not isinstance(items, list):
            raise RuntimeError(f"Approved ticket was not persisted: {after_data}")
        first_item = items[0] if items else None
        persisted_ticket = (
            first_item.get("ticket") if isinstance(first_item, dict) else None
        )
        if (
            not isinstance(persisted_ticket, dict)
            or persisted_ticket.get("id") != created_ticket_id
        ):
            raise RuntimeError(f"Unexpected persisted ticket: {after_data}")
    finally:
        await agent_client.close()

    print("CustomerOps MCP 集成成功: 4 个 Agent 工具、人工审批和审计写入均正常")


if __name__ == "__main__":
    asyncio.run(check_integration())
