"""SQLite persistence with transactions, audit events, and approvals."""

import json
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from private_gpt.customerops.errors import ApprovalError, ConflictError, NotFoundError
from private_gpt.customerops.models import (
    ActionType,
    ApprovalRequest,
    ApprovedActionResult,
    Customer,
    CustomerStatus,
    CustomerTier,
    Ticket,
    TicketEvent,
    TicketHistoryItem,
    TicketPriority,
    TicketStatus,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class CustomerOpsRepository:
    """Own the CustomerOps SQLite database and its transactional writes."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).expanduser().resolve().parent.mkdir(
                parents=True,
                exist_ok=True,
            )

        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.database_path,
            check_same_thread=False,
            timeout=30,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        if self.database_path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
        self.initialize()

    def initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS customers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    tier TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tickets (
                    id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL REFERENCES customers(id),
                    subject TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    assignee TEXT,
                    version INTEGER NOT NULL DEFAULT 1,
                    request_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tickets_customer_updated
                    ON tickets(customer_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS ticket_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT NOT NULL REFERENCES tickets(id),
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_ticket_events_ticket
                    ON ticket_events(ticket_id, id);

                CREATE TABLE IF NOT EXISTS pending_actions (
                    approval_token TEXT PRIMARY KEY,
                    action_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def upsert_customer(
        self,
        *,
        customer_id: str,
        name: str,
        email: str,
        tier: CustomerTier,
        status: CustomerStatus = CustomerStatus.ACTIVE,
    ) -> Customer:
        created_at = _to_iso(_utc_now())
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO customers(id, name, email, tier, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    email = excluded.email,
                    tier = excluded.tier,
                    status = excluded.status
                """,
                (
                    customer_id,
                    name,
                    email.lower(),
                    tier.value,
                    status.value,
                    created_at,
                ),
            )
        customer = self.get_customer(customer_id=customer_id)
        assert customer is not None
        return customer

    def get_customer(
        self,
        *,
        customer_id: str | None = None,
        email: str | None = None,
    ) -> Customer | None:
        if customer_id is not None:
            query = "SELECT * FROM customers WHERE id = ?"
            parameters = (customer_id,)
        elif email is not None:
            query = "SELECT * FROM customers WHERE email = ? COLLATE NOCASE"
            parameters = (email.lower(),)
        else:
            raise ValueError("customer_id or email is required")

        with self._lock:
            row = self._connection.execute(query, parameters).fetchone()
        return self._customer_from_row(row) if row is not None else None

    def get_ticket(self, ticket_id: str) -> Ticket | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM tickets WHERE id = ?",
                (ticket_id,),
            ).fetchone()
        return self._ticket_from_row(row) if row is not None else None

    def get_ticket_history(
        self,
        *,
        customer_id: str,
        status: TicketStatus | None,
        limit: int,
    ) -> list[TicketHistoryItem]:
        parameters: list[Any] = [customer_id]
        status_filter = ""
        if status is not None:
            status_filter = " AND status = ?"
            parameters.append(status.value)
        parameters.append(limit)

        with self._lock:
            ticket_rows = self._connection.execute(
                """
                SELECT * FROM tickets
                WHERE customer_id = ?
                """
                + status_filter
                + " ORDER BY updated_at DESC LIMIT ?",
                parameters,
            ).fetchall()

            items: list[TicketHistoryItem] = []
            for ticket_row in ticket_rows:
                ticket = self._ticket_from_row(ticket_row)
                event_rows = self._connection.execute(
                    "SELECT * FROM ticket_events WHERE ticket_id = ? ORDER BY id",
                    (ticket.id,),
                ).fetchall()
                items.append(
                    TicketHistoryItem(
                        ticket=ticket,
                        events=[self._event_from_row(row) for row in event_rows],
                    )
                )
        return items

    def request_approval(
        self,
        *,
        action: ActionType,
        payload: dict[str, Any],
        preview: dict[str, Any],
        ttl_minutes: int = 10,
    ) -> ApprovalRequest:
        created_at = _utc_now()
        expires_at = created_at + timedelta(minutes=ttl_minutes)
        approval_token = secrets.token_urlsafe(24)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO pending_actions(
                    approval_token, action_type, payload_json,
                    created_at, expires_at, used_at
                ) VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (
                    approval_token,
                    action.value,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    _to_iso(created_at),
                    _to_iso(expires_at),
                ),
            )
        return ApprovalRequest(
            action=action,
            approval_token=approval_token,
            expires_at=expires_at,
            preview=preview,
            message=(
                "This write has not been executed. A human must approve the token "
                "through approve_ticket_action before it expires."
            ),
        )

    def approve_action(
        self,
        *,
        approval_token: str,
        approved_by: str,
    ) -> ApprovedActionResult:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                pending = self._connection.execute(
                    "SELECT * FROM pending_actions WHERE approval_token = ?",
                    (approval_token,),
                ).fetchone()
                if pending is None:
                    raise NotFoundError("Approval token was not found")
                if pending["used_at"] is not None:
                    raise ApprovalError("Approval token has already been used")
                if datetime.fromisoformat(pending["expires_at"]) <= _utc_now():
                    raise ApprovalError("Approval token has expired")

                action = ActionType(pending["action_type"])
                payload = json.loads(pending["payload_json"])
                if action is ActionType.CREATE_TICKET:
                    ticket, event_id = self._create_ticket(payload, approved_by)
                elif action is ActionType.UPDATE_TICKET:
                    ticket, event_id = self._update_ticket(payload, approved_by)
                else:  # pragma: no cover - protected by ActionType
                    raise ApprovalError(f"Unsupported action: {action}")

                used_at = _to_iso(_utc_now())
                updated = self._connection.execute(
                    """
                    UPDATE pending_actions
                    SET used_at = ?
                    WHERE approval_token = ? AND used_at IS NULL
                    """,
                    (used_at, approval_token),
                )
                if updated.rowcount != 1:
                    raise ApprovalError("Approval token was consumed concurrently")
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

        return ApprovedActionResult(
            action=action,
            ticket=ticket,
            audit_event_id=event_id,
            message=f"{action.value} completed and recorded in the audit timeline.",
        )

    def seed_demo_data(self) -> None:
        self.upsert_customer(
            customer_id="CUS-1001",
            name="林晓雨",
            email="xiaoyu.lin@example.com",
            tier=CustomerTier.ENTERPRISE,
        )
        self.upsert_customer(
            customer_id="CUS-1002",
            name="陈涛",
            email="tao.chen@example.com",
            tier=CustomerTier.PREMIUM,
        )

        now = _to_iso(_utc_now())
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO tickets(
                    id, customer_id, subject, description, status, priority,
                    assignee, version, request_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "TKT-DEMO-1001",
                    "CUS-1001",
                    "Unable to export monthly report",
                    "The CSV export timed out for the July monthly report.",
                    TicketStatus.RESOLVED.value,
                    TicketPriority.HIGH.value,
                    "support-l2",
                    1,
                    "demo-seed-ticket-1001",
                    now,
                    now,
                ),
            )
            if cursor.rowcount == 1:
                self._connection.execute(
                    """
                    INSERT INTO ticket_events(
                        ticket_id, event_type, actor, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        "TKT-DEMO-1001",
                        "ticket_seeded",
                        "system",
                        json.dumps(
                            {"resolution": "Increased export worker timeout"},
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )

    def _create_ticket(
        self,
        payload: dict[str, Any],
        approved_by: str,
    ) -> tuple[Ticket, int]:
        customer = self._connection.execute(
            "SELECT id FROM customers WHERE id = ?",
            (payload["customer_id"],),
        ).fetchone()
        if customer is None:
            raise NotFoundError(f"Customer {payload['customer_id']} was not found")

        existing = self._connection.execute(
            "SELECT * FROM tickets WHERE request_id = ?",
            (payload["request_id"],),
        ).fetchone()
        if existing is not None:
            ticket = self._ticket_from_row(existing)
            expected = (
                payload["customer_id"],
                payload["subject"],
                payload["description"],
                payload["priority"],
            )
            actual = (
                ticket.customer_id,
                ticket.subject,
                ticket.description,
                ticket.priority.value,
            )
            if actual != expected:
                raise ConflictError(
                    "request_id is already associated with a different ticket"
                )
            event_id = self._insert_event(
                ticket_id=ticket.id,
                event_type="ticket_create_replayed",
                actor=approved_by,
                payload={
                    "requested_by": payload["requested_by"],
                    "request_id": payload["request_id"],
                },
            )
            return ticket, event_id

        ticket_id = f"TKT-{uuid4().hex[:12].upper()}"
        now = _to_iso(_utc_now())
        self._connection.execute(
            """
            INSERT INTO tickets(
                id, customer_id, subject, description, status, priority,
                assignee, version, request_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, 1, ?, ?, ?)
            """,
            (
                ticket_id,
                payload["customer_id"],
                payload["subject"],
                payload["description"],
                TicketStatus.OPEN.value,
                payload["priority"],
                payload["request_id"],
                now,
                now,
            ),
        )
        event_id = self._insert_event(
            ticket_id=ticket_id,
            event_type="ticket_created",
            actor=approved_by,
            payload={
                "requested_by": payload["requested_by"],
                "request_id": payload["request_id"],
                "priority": payload["priority"],
            },
        )
        row = self._connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        assert row is not None
        return self._ticket_from_row(row), event_id

    def _update_ticket(
        self,
        payload: dict[str, Any],
        approved_by: str,
    ) -> tuple[Ticket, int]:
        current_row = self._connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (payload["ticket_id"],),
        ).fetchone()
        if current_row is None:
            raise NotFoundError(f"Ticket {payload['ticket_id']} was not found")
        current = self._ticket_from_row(current_row)
        if current.version != payload["expected_version"]:
            raise ConflictError(
                f"Ticket version changed from {payload['expected_version']} "
                f"to {current.version}; review the latest ticket before retrying"
            )

        changes: dict[str, Any] = payload["changes"]
        assignments: list[str] = []
        values: list[Any] = []
        for field in ("status", "priority", "assignee"):
            if field in changes:
                assignments.append(f"{field} = ?")
                values.append(changes[field])
        assignments.extend(["version = version + 1", "updated_at = ?"])
        values.append(_to_iso(_utc_now()))
        values.extend([current.id, current.version])

        updated = self._connection.execute(
            f"""
            UPDATE tickets
            SET {", ".join(assignments)}
            WHERE id = ? AND version = ?
            """,
            values,
        )
        if updated.rowcount != 1:
            raise ConflictError("Ticket was updated concurrently")

        event_id = self._insert_event(
            ticket_id=current.id,
            event_type="ticket_updated",
            actor=approved_by,
            payload={
                "requested_by": payload["requested_by"],
                "note": payload["note"],
                "before_version": current.version,
                "changes": changes,
            },
        )
        row = self._connection.execute(
            "SELECT * FROM tickets WHERE id = ?",
            (current.id,),
        ).fetchone()
        assert row is not None
        return self._ticket_from_row(row), event_id

    def _insert_event(
        self,
        *,
        ticket_id: str,
        event_type: str,
        actor: str,
        payload: dict[str, Any],
    ) -> int:
        cursor = self._connection.execute(
            """
            INSERT INTO ticket_events(
                ticket_id, event_type, actor, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                event_type,
                actor,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                _to_iso(_utc_now()),
            ),
        )
        assert cursor.lastrowid is not None
        return int(cursor.lastrowid)

    @staticmethod
    def _customer_from_row(row: sqlite3.Row) -> Customer:
        return Customer.model_validate(dict(row))

    @staticmethod
    def _ticket_from_row(row: sqlite3.Row) -> Ticket:
        return Ticket.model_validate(dict(row))

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> TicketEvent:
        values = dict(row)
        values["payload"] = json.loads(values.pop("payload_json"))
        return TicketEvent.model_validate(values)
