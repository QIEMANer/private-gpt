"""MCP server exposing CustomerOps tools to PrivateGPT agents."""

import argparse
import os
import secrets
from pathlib import Path

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from private_gpt.customerops.errors import ApprovalError
from private_gpt.customerops.models import (
    ApprovalRequest,
    ApprovedActionResult,
    CustomerLookupResult,
    TicketHistoryResult,
    TicketPriority,
    TicketStatus,
)
from private_gpt.customerops.repository import CustomerOpsRepository
from private_gpt.customerops.service import CustomerOpsService

ACCESS_SCOPE = "customerops:access"
APPROVE_SCOPE = "customerops:approve"

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
STAGE_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
APPROVE_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


class CustomerOpsTokenVerifier(TokenVerifier):
    """Verify local development tokens and attach server-trusted identities."""

    def __init__(
        self,
        *,
        agent_token: str,
        admin_token: str,
        issuer: str,
        resource: str,
        admin_subject: str = "local-admin",
    ) -> None:
        if min(len(agent_token), len(admin_token)) < 32:
            raise ValueError("CustomerOps tokens must contain at least 32 characters")
        if secrets.compare_digest(agent_token, admin_token):
            raise ValueError("Agent and admin tokens must be different")
        self._agent_token = agent_token
        self._admin_token = admin_token
        self._issuer = issuer
        self._resource = resource
        self._admin_subject = admin_subject

    async def verify_token(self, token: str) -> AccessToken | None:
        if secrets.compare_digest(token, self._agent_token):
            return AccessToken(
                token=token,
                client_id="privategpt-agent",
                subject="privategpt-agent",
                scopes=[ACCESS_SCOPE],
                resource=self._resource,
                claims={"iss": self._issuer},
            )
        if secrets.compare_digest(token, self._admin_token):
            return AccessToken(
                token=token,
                client_id="customerops-admin",
                subject=self._admin_subject,
                scopes=[ACCESS_SCOPE, APPROVE_SCOPE],
                resource=self._resource,
                claims={"iss": self._issuer},
            )
        return None


def build_customerops_server(
    service: CustomerOpsService,
    *,
    auth: AuthSettings | None = None,
    token_verifier: TokenVerifier | None = None,
) -> MCPServer[None]:
    server: MCPServer[None] = MCPServer(
        name="customerops",
        title="CustomerOps Ticket Service",
        description="Customer lookup and audited support-ticket operations.",
        instructions=(
            "Read customer context before proposing a ticket write. "
            "create_ticket and update_ticket only stage an approval request; "
            "they never execute the write directly."
        ),
        version="0.1.0",
        log_level="WARNING",
        auth=auth,
        token_verifier=token_verifier,
    )

    @server.tool(
        name="get_customer",
        description=(
            "Look up one customer by customer_id or email. Provide exactly one."
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def get_customer(
        customer_id: str | None = None,
        email: str | None = None,
    ) -> CustomerLookupResult:
        return service.get_customer(customer_id=customer_id, email=email)

    @server.tool(
        name="get_ticket_history",
        description=(
            "Return a customer's recent tickets together with their audit events."
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def get_ticket_history(
        customer_id: str,
        status: TicketStatus | None = None,
        limit: int = 20,
    ) -> TicketHistoryResult:
        return service.get_ticket_history(
            customer_id=customer_id,
            status=status,
            limit=limit,
        )

    @server.tool(
        name="create_ticket",
        description=(
            "Validate and stage a new support ticket. This returns an approval "
            "token and does not create the ticket until a human approves it."
        ),
        annotations=STAGE_WRITE,
        structured_output=True,
    )
    def create_ticket(
        customer_id: str,
        subject: str,
        description: str,
        request_id: str,
        requested_by: str,
        priority: TicketPriority = TicketPriority.NORMAL,
    ) -> ApprovalRequest:
        return service.create_ticket(
            customer_id=customer_id,
            subject=subject,
            description=description,
            priority=priority,
            request_id=request_id,
            requested_by=requested_by,
        )

    @server.tool(
        name="update_ticket",
        description=(
            "Validate and stage a version-checked ticket update. This returns an "
            "approval token and does not change the ticket until human approval."
        ),
        annotations=STAGE_WRITE,
        structured_output=True,
    )
    def update_ticket(
        ticket_id: str,
        expected_version: int,
        note: str,
        requested_by: str,
        status: TicketStatus | None = None,
        priority: TicketPriority | None = None,
        assignee: str | None = None,
    ) -> ApprovalRequest:
        return service.update_ticket(
            ticket_id=ticket_id,
            expected_version=expected_version,
            note=note,
            requested_by=requested_by,
            status=status,
            priority=priority,
            assignee=assignee,
        )

    @server.tool(
        name="approve_ticket_action",
        description=(
            "Execute one previously staged ticket action after explicit human "
            "approval. Do not expose this tool to an autonomous Agent."
        ),
        annotations=APPROVE_WRITE,
        structured_output=True,
    )
    def approve_ticket_action(
        approval_token: str,
    ) -> ApprovedActionResult:
        access_token = get_access_token()
        if access_token is None or APPROVE_SCOPE not in access_token.scopes:
            raise ApprovalError("A server-authenticated approver is required")
        approved_by = access_token.subject or access_token.client_id
        return service.approve_ticket_action(
            approval_token=approval_token,
            approved_by=approved_by,
        )

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "customerops"})

    return server


def default_database_path() -> str | Path:
    configured = os.environ.get("CUSTOMEROPS_DB_PATH")
    if configured:
        if configured == ":memory:":
            return configured
        return Path(configured).expanduser().resolve()
    pgpt_home = Path(os.environ.get("PGPT_HOME", Path.cwd()))
    return (pgpt_home / "customerops" / "customerops.db").resolve()


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _required_secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Set {name} before starting CustomerOps MCP")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the CustomerOps MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "sse", "streamable-http"),
        default="streamable-http",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--path", default="/mcp")
    parser.add_argument("--seed-demo", action="store_true")
    args = parser.parse_args()

    repository = CustomerOpsRepository(default_database_path())
    service = CustomerOpsService(repository)
    if args.seed_demo or _env_flag("CUSTOMEROPS_SEED_DEMO"):
        service.seed_demo_data()
    if args.transport != "streamable-http":
        raise RuntimeError(
            "CustomerOps requires streamable-http so bearer authentication "
            "protects the approval boundary"
        )

    base_url = f"http://{args.host}:{args.port}"
    resource_url = f"{base_url}{args.path}"
    token_verifier = CustomerOpsTokenVerifier(
        agent_token=_required_secret("CUSTOMEROPS_AGENT_TOKEN"),
        admin_token=_required_secret("CUSTOMEROPS_ADMIN_TOKEN"),
        issuer=base_url,
        resource=resource_url,
        admin_subject=os.environ.get("CUSTOMEROPS_ADMIN_SUBJECT", "local-admin"),
    )
    server = build_customerops_server(
        service,
        auth=AuthSettings(
            issuer_url=base_url,
            resource_server_url=resource_url,
            required_scopes=[ACCESS_SCOPE],
        ),
        token_verifier=token_verifier,
    )

    try:
        server.run(
            "streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
            json_response=True,
            stateless_http=True,
        )
    finally:
        repository.close()


if __name__ == "__main__":
    main()
