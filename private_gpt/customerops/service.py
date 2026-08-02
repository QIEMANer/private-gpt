"""CustomerOps business rules and human-approval workflow."""

import re
from typing import Any

from private_gpt.customerops.errors import ConflictError, NotFoundError
from private_gpt.customerops.models import (
    ActionType,
    ApprovalRequest,
    ApprovedActionResult,
    CustomerLookupResult,
    TicketHistoryResult,
    TicketPriority,
    TicketStatus,
)
from private_gpt.customerops.repository import CustomerOpsRepository

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

_ALLOWED_STATUS_TRANSITIONS: dict[TicketStatus, set[TicketStatus]] = {
    TicketStatus.OPEN: {
        TicketStatus.IN_PROGRESS,
        TicketStatus.WAITING_CUSTOMER,
        TicketStatus.RESOLVED,
        TicketStatus.CLOSED,
    },
    TicketStatus.IN_PROGRESS: {
        TicketStatus.WAITING_CUSTOMER,
        TicketStatus.RESOLVED,
        TicketStatus.CLOSED,
    },
    TicketStatus.WAITING_CUSTOMER: {
        TicketStatus.IN_PROGRESS,
        TicketStatus.RESOLVED,
        TicketStatus.CLOSED,
    },
    TicketStatus.RESOLVED: {TicketStatus.IN_PROGRESS, TicketStatus.CLOSED},
    TicketStatus.CLOSED: set(),
}


class CustomerOpsService:
    def __init__(self, repository: CustomerOpsRepository) -> None:
        self.repository = repository

    def get_customer(
        self,
        *,
        customer_id: str | None = None,
        email: str | None = None,
    ) -> CustomerLookupResult:
        customer_id = customer_id.strip() if customer_id else None
        email = email.strip().lower() if email else None
        if bool(customer_id) == bool(email):
            raise ValueError("Provide exactly one of customer_id or email")
        if email and not _EMAIL_PATTERN.fullmatch(email):
            raise ValueError("email is not valid")

        customer = self.repository.get_customer(
            customer_id=customer_id,
            email=email,
        )
        if customer is None:
            return CustomerLookupResult(
                found=False,
                message="No matching customer was found.",
            )
        return CustomerLookupResult(
            found=True,
            customer=customer,
            message="Customer found.",
        )

    def get_ticket_history(
        self,
        *,
        customer_id: str,
        status: TicketStatus | None = None,
        limit: int = 20,
    ) -> TicketHistoryResult:
        customer_id = self._required(customer_id, "customer_id", 1, 100)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        customer = self.repository.get_customer(customer_id=customer_id)
        if customer is None:
            raise NotFoundError(f"Customer {customer_id} was not found")
        items = self.repository.get_ticket_history(
            customer_id=customer_id,
            status=status,
            limit=limit,
        )
        return TicketHistoryResult(
            customer=customer,
            count=len(items),
            items=items,
        )

    def create_ticket(
        self,
        *,
        customer_id: str,
        subject: str,
        description: str,
        priority: TicketPriority,
        request_id: str,
        requested_by: str,
    ) -> ApprovalRequest:
        customer_id = self._required(customer_id, "customer_id", 1, 100)
        subject = self._required(subject, "subject", 5, 200)
        description = self._required(description, "description", 10, 4000)
        request_id = self._required(request_id, "request_id", 8, 128)
        requested_by = self._required(requested_by, "requested_by", 2, 100)
        priority = TicketPriority(priority)

        customer = self.repository.get_customer(customer_id=customer_id)
        if customer is None:
            raise NotFoundError(f"Customer {customer_id} was not found")

        payload = {
            "customer_id": customer_id,
            "subject": subject,
            "description": description,
            "priority": priority.value,
            "request_id": request_id,
            "requested_by": requested_by,
        }
        preview = {
            "customer": customer.model_dump(mode="json"),
            "ticket": {
                "subject": subject,
                "description": description,
                "priority": priority.value,
                "initial_status": TicketStatus.OPEN.value,
                "request_id": request_id,
            },
        }
        return self.repository.request_approval(
            action=ActionType.CREATE_TICKET,
            payload=payload,
            preview=preview,
        )

    def update_ticket(
        self,
        *,
        ticket_id: str,
        expected_version: int,
        note: str,
        requested_by: str,
        status: TicketStatus | None = None,
        priority: TicketPriority | None = None,
        assignee: str | None = None,
    ) -> ApprovalRequest:
        ticket_id = self._required(ticket_id, "ticket_id", 1, 100)
        note = self._required(note, "note", 3, 1000)
        requested_by = self._required(requested_by, "requested_by", 2, 100)
        if expected_version < 1:
            raise ValueError("expected_version must be at least 1")

        ticket = self.repository.get_ticket(ticket_id)
        if ticket is None:
            raise NotFoundError(f"Ticket {ticket_id} was not found")
        if ticket.version != expected_version:
            raise ConflictError(
                f"Ticket version is {ticket.version}, not {expected_version}; "
                "read the latest history before updating"
            )

        changes: dict[str, Any] = {}
        if status is not None:
            status = TicketStatus(status)
            if status == ticket.status:
                raise ValueError("status is already set to the requested value")
            if status not in _ALLOWED_STATUS_TRANSITIONS[ticket.status]:
                raise ValueError(
                    f"Cannot transition ticket from {ticket.status.value} "
                    f"to {status.value}"
                )
            changes["status"] = status.value
        if priority is not None:
            priority = TicketPriority(priority)
            if priority != ticket.priority:
                changes["priority"] = priority.value
        if assignee is not None:
            assignee = self._required(assignee, "assignee", 2, 100)
            if assignee != ticket.assignee:
                changes["assignee"] = assignee
        if not changes:
            raise ValueError(
                "Provide at least one changed status, priority, or assignee"
            )

        payload = {
            "ticket_id": ticket_id,
            "expected_version": expected_version,
            "changes": changes,
            "note": note,
            "requested_by": requested_by,
        }
        preview = {
            "before": ticket.model_dump(mode="json"),
            "changes": changes,
            "note": note,
        }
        return self.repository.request_approval(
            action=ActionType.UPDATE_TICKET,
            payload=payload,
            preview=preview,
        )

    def approve_ticket_action(
        self,
        *,
        approval_token: str,
        approved_by: str,
    ) -> ApprovedActionResult:
        approval_token = self._required(
            approval_token,
            "approval_token",
            10,
            200,
        )
        approved_by = self._required(approved_by, "approved_by", 2, 100)
        return self.repository.approve_action(
            approval_token=approval_token,
            approved_by=approved_by,
        )

    def seed_demo_data(self) -> None:
        self.repository.seed_demo_data()

    @staticmethod
    def _required(value: str, field: str, minimum: int, maximum: int) -> str:
        normalized = value.strip()
        if not minimum <= len(normalized) <= maximum:
            raise ValueError(
                f"{field} length must be between {minimum} and {maximum} characters"
            )
        return normalized
