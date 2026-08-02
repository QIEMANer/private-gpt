"""Typed CustomerOps domain and tool response models."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CustomerTier(StrEnum):
    STANDARD = "standard"
    PREMIUM = "premium"
    ENTERPRISE = "enterprise"


class CustomerStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


class TicketPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TicketStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING_CUSTOMER = "waiting_customer"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ActionType(StrEnum):
    CREATE_TICKET = "create_ticket"
    UPDATE_TICKET = "update_ticket"


class Customer(BaseModel):
    id: str
    name: str
    email: str
    tier: CustomerTier
    status: CustomerStatus
    created_at: datetime

    model_config = ConfigDict(frozen=True)


class Ticket(BaseModel):
    id: str
    customer_id: str
    subject: str
    description: str
    status: TicketStatus
    priority: TicketPriority
    assignee: str | None = None
    version: int = Field(ge=1)
    request_id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(frozen=True)


class TicketEvent(BaseModel):
    id: int
    ticket_id: str
    event_type: str
    actor: str
    payload: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(frozen=True)


class CustomerLookupResult(BaseModel):
    found: bool
    customer: Customer | None = None
    message: str


class TicketHistoryItem(BaseModel):
    ticket: Ticket
    events: list[TicketEvent] = Field(default_factory=list)


class TicketHistoryResult(BaseModel):
    customer: Customer
    count: int
    items: list[TicketHistoryItem] = Field(default_factory=list)


class ApprovalRequest(BaseModel):
    status: Literal["approval_required"] = "approval_required"
    action: ActionType
    approval_token: str
    expires_at: datetime
    preview: dict[str, Any]
    message: str


class ApprovedActionResult(BaseModel):
    status: Literal["completed"] = "completed"
    action: ActionType
    ticket: Ticket
    audit_event_id: int
    message: str
