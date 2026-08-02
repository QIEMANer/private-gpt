import contextlib
import os
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from private_gpt.customerops.errors import ApprovalError, ConflictError
from private_gpt.customerops.models import (
    ActionType,
    TicketPriority,
    TicketStatus,
)
from private_gpt.customerops.repository import CustomerOpsRepository
from private_gpt.customerops.service import CustomerOpsService


def _build_service() -> tuple[CustomerOpsRepository, CustomerOpsService]:
    repository = CustomerOpsRepository(":memory:")
    service = CustomerOpsService(repository)
    service.seed_demo_data()
    return repository, service


@contextlib.contextmanager
def _writable_test_directory() -> Iterator[Path]:
    root = Path(os.environ.get("PGPT_TEST_TEMP_ROOT", Path.cwd() / ".test-runtime"))
    root.mkdir(mode=0o777, parents=True, exist_ok=True)
    directory = root / f"customerops-{uuid4().hex}"
    directory.mkdir(mode=0o777)
    try:
        yield directory
    finally:
        shutil.rmtree(directory)
        with contextlib.suppress(OSError):
            root.rmdir()


def test_customer_lookup_and_seeded_ticket_history() -> None:
    repository, service = _build_service()
    try:
        lookup = service.get_customer(email="XIAOYU.LIN@example.com")
        assert lookup.found is True
        assert lookup.customer is not None
        assert lookup.customer.id == "CUS-1001"

        history = service.get_ticket_history(customer_id="CUS-1001")
        assert history.count == 1
        assert history.items[0].ticket.id == "TKT-DEMO-1001"
        assert history.items[0].events[0].event_type == "ticket_seeded"
    finally:
        repository.close()


def test_ticket_writes_require_approval_and_create_audit_events() -> None:
    repository, service = _build_service()
    try:
        approval = service.create_ticket(
            customer_id="CUS-1002",
            subject="Login verification code never arrives",
            description="The customer retried three times but received no email.",
            priority=TicketPriority.HIGH,
            request_id="conversation-20260802-0001",
            requested_by="support-agent",
        )
        assert approval.action is ActionType.CREATE_TICKET
        assert service.get_ticket_history(customer_id="CUS-1002").count == 0

        created = service.approve_ticket_action(
            approval_token=approval.approval_token,
            approved_by="human-supervisor",
        )
        assert created.ticket.status is TicketStatus.OPEN
        assert created.ticket.version == 1
        assert service.get_ticket_history(customer_id="CUS-1002").count == 1

        update_approval = service.update_ticket(
            ticket_id=created.ticket.id,
            expected_version=1,
            note="Assigned to identity support after human review.",
            requested_by="support-agent",
            status=TicketStatus.IN_PROGRESS,
            assignee="identity-support",
        )
        unchanged = repository.get_ticket(created.ticket.id)
        assert unchanged is not None
        assert unchanged.version == 1

        updated = service.approve_ticket_action(
            approval_token=update_approval.approval_token,
            approved_by="human-supervisor",
        )
        assert updated.ticket.status is TicketStatus.IN_PROGRESS
        assert updated.ticket.assignee == "identity-support"
        assert updated.ticket.version == 2

        history = service.get_ticket_history(customer_id="CUS-1002")
        assert [event.event_type for event in history.items[0].events] == [
            "ticket_created",
            "ticket_updated",
        ]

        with pytest.raises(ApprovalError, match="already been used"):
            service.approve_ticket_action(
                approval_token=update_approval.approval_token,
                approved_by="human-supervisor",
            )
    finally:
        repository.close()


def test_optimistic_lock_rejects_stale_approved_update() -> None:
    repository, service = _build_service()
    try:
        create_approval = service.create_ticket(
            customer_id="CUS-1002",
            subject="Billing page shows an incorrect total",
            description="The displayed total differs from the invoice by 10 yuan.",
            priority=TicketPriority.NORMAL,
            request_id="conversation-20260802-0002",
            requested_by="support-agent",
        )
        ticket = service.approve_ticket_action(
            approval_token=create_approval.approval_token,
            approved_by="human-supervisor",
        ).ticket

        first = service.update_ticket(
            ticket_id=ticket.id,
            expected_version=1,
            note="Escalate the billing discrepancy.",
            requested_by="support-agent",
            priority=TicketPriority.URGENT,
        )
        stale = service.update_ticket(
            ticket_id=ticket.id,
            expected_version=1,
            note="Assign the original ticket version.",
            requested_by="support-agent",
            assignee="billing-support",
        )
        service.approve_ticket_action(
            approval_token=first.approval_token,
            approved_by="human-supervisor",
        )

        with pytest.raises(ConflictError, match="version changed"):
            service.approve_ticket_action(
                approval_token=stale.approval_token,
                approved_by="human-supervisor",
            )
    finally:
        repository.close()


def test_create_request_id_is_idempotent_and_rejects_different_payload() -> None:
    repository, service = _build_service()
    try:
        arguments = {
            "customer_id": "CUS-1002",
            "subject": "Repeated request should create one ticket",
            "description": "The same Agent request may be retried after a timeout.",
            "priority": TicketPriority.NORMAL,
            "request_id": "conversation-20260802-idempotent",
            "requested_by": "support-agent",
        }
        first = service.create_ticket(**arguments)
        first_result = service.approve_ticket_action(
            approval_token=first.approval_token,
            approved_by="human-supervisor",
        )

        retry = service.create_ticket(**arguments)
        retry_result = service.approve_ticket_action(
            approval_token=retry.approval_token,
            approved_by="human-supervisor",
        )
        assert retry_result.ticket.id == first_result.ticket.id
        history = service.get_ticket_history(customer_id="CUS-1002")
        assert history.count == 1
        assert [event.event_type for event in history.items[0].events] == [
            "ticket_created",
            "ticket_create_replayed",
        ]

        changed = service.create_ticket(
            **{**arguments, "priority": TicketPriority.URGENT}
        )
        with pytest.raises(ConflictError, match="different ticket"):
            service.approve_ticket_action(
                approval_token=changed.approval_token,
                approved_by="human-supervisor",
            )
    finally:
        repository.close()


def test_one_approval_token_is_serialized_across_database_connections() -> None:
    with _writable_test_directory() as test_directory:
        database_path = test_directory / "customerops.db"
        first_repository = CustomerOpsRepository(database_path)
        second_repository = CustomerOpsRepository(database_path)
        first_service = CustomerOpsService(first_repository)
        second_service = CustomerOpsService(second_repository)
        first_service.seed_demo_data()
        try:
            approval = first_service.create_ticket(
                customer_id="CUS-1002",
                subject="Concurrent approval should create one ticket",
                description="Two service instances attempt to approve the same token.",
                priority=TicketPriority.HIGH,
                request_id="conversation-20260802-concurrent",
                requested_by="support-agent",
            )

            def approve(service: CustomerOpsService, actor: str) -> object:
                try:
                    return service.approve_ticket_action(
                        approval_token=approval.approval_token,
                        approved_by=actor,
                    )
                except Exception as error:
                    return error

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(
                    executor.map(
                        lambda pair: approve(*pair),
                        [
                            (first_service, "supervisor-one"),
                            (second_service, "supervisor-two"),
                        ],
                    )
                )

            assert sum(not isinstance(result, Exception) for result in results) == 1
            errors = [result for result in results if isinstance(result, Exception)]
            assert len(errors) == 1
            assert isinstance(errors[0], ApprovalError)
            assert "already been used" in str(errors[0])
            assert first_service.get_ticket_history(customer_id="CUS-1002").count == 1
        finally:
            second_repository.close()
            first_repository.close()
