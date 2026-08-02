from private_gpt.customerops.mcp_server import (
    ACCESS_SCOPE,
    APPROVE_SCOPE,
    CustomerOpsTokenVerifier,
    build_customerops_server,
    default_database_path,
)
from private_gpt.customerops.repository import CustomerOpsRepository
from private_gpt.customerops.service import CustomerOpsService


async def test_mcp_server_exposes_agent_tools_and_separate_approval_tool() -> None:
    repository = CustomerOpsRepository(":memory:")
    service = CustomerOpsService(repository)
    service.seed_demo_data()
    server = build_customerops_server(service)
    try:
        tools = await server.list_tools()
        tools_by_name = {tool.name: tool for tool in tools}

        assert set(tools_by_name) == {
            "get_customer",
            "get_ticket_history",
            "create_ticket",
            "update_ticket",
            "approve_ticket_action",
        }
        assert tools_by_name["get_customer"].annotations is not None
        assert tools_by_name["get_customer"].annotations.read_only_hint is True
        assert tools_by_name["approve_ticket_action"].annotations is not None
        assert (
            tools_by_name["approve_ticket_action"].annotations.destructive_hint is True
        )
        assert (
            "approved_by"
            not in tools_by_name["approve_ticket_action"].input_schema["properties"]
        )

        result = await server.call_tool(
            "get_customer",
            {"customer_id": "CUS-1001"},
        )
        assert result.is_error is False
        assert result.structured_content is not None
        assert result.structured_content["found"] is True
        assert result.structured_content["customer"]["id"] == "CUS-1001"
    finally:
        repository.close()


def test_memory_database_path_keeps_sqlite_special_value(monkeypatch) -> None:
    monkeypatch.setenv("CUSTOMEROPS_DB_PATH", ":memory:")

    assert default_database_path() == ":memory:"


async def test_token_verifier_assigns_server_trusted_scopes_and_identity() -> None:
    verifier = CustomerOpsTokenVerifier(
        agent_token="agent-token-00000000000000000000000001",
        admin_token="admin-token-00000000000000000000000001",
        issuer="http://127.0.0.1:8091",
        resource="http://127.0.0.1:8091/mcp",
        admin_subject="supervisor-42",
    )

    agent = await verifier.verify_token("agent-token-00000000000000000000000001")
    assert agent is not None
    assert agent.scopes == [ACCESS_SCOPE]
    assert agent.subject == "privategpt-agent"

    admin = await verifier.verify_token("admin-token-00000000000000000000000001")
    assert admin is not None
    assert admin.scopes == [ACCESS_SCOPE, APPROVE_SCOPE]
    assert admin.subject == "supervisor-42"

    assert await verifier.verify_token("invalid-token") is None
