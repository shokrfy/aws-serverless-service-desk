from datetime import UTC, datetime

import pytest

from servicedesk import domain
from servicedesk.domain import DomainError, User


@pytest.mark.parametrize(("priority", "expected"), [("P1", "04:00"), ("P2", "08:00")])
def test_due_time_follows_priority(priority, expected):
    assert domain.due_at(priority, datetime(2026, 1, 1, tzinfo=UTC)) == f"2026-01-01T{expected}:00.000Z"


def test_sla_targets_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SLA_MINUTES", "P1=2,P2=5,P3=10,P4=20")
    assert domain.sla_minutes("P1") == 2


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"title": "  ", "description": "x"},
        {"title": 5, "description": "x"},
        {"title": "x" * 121, "description": "x"},
        {"title": "x", "description": "x", "priority": "P9"},
        {"title": "x", "description": "x", "kind": "party"},
    ],
)
def test_bad_tickets_are_refused(bad):
    with pytest.raises(DomainError):
        domain.validate_new_ticket(bad)


def test_unknown_fields_are_dropped():
    """Mass assignment: a caller cannot set status, requester or dueAt."""
    fields = domain.validate_new_ticket({"title": "x", "description": "y", "status": "closed", "requester": "boss"})
    assert set(fields) == {"title", "description", "kind", "category", "priority"}


def test_every_transition_outside_the_table_is_refused():
    for source in domain.STATUSES:
        for target in domain.STATUSES:
            if source == target:
                continue
            ticket = {"status": source, "priority": "P3"}
            if target in domain.TRANSITIONS.get(source, ()):
                assert domain.validate_changes(ticket, {"status": target}) == {"status": target}
            else:
                with pytest.raises(DomainError):
                    domain.validate_changes(ticket, {"status": target})


def test_no_agent_can_skip_the_approval():
    assert "pending_approval" not in domain.TRANSITIONS
    assert all("pending_approval" not in targets for targets in domain.TRANSITIONS.values())


@pytest.mark.parametrize(
    ("ticket", "change"),
    [
        ({"status": "closed", "priority": "P3"}, {"priority": "P1"}),
        ({"status": "open", "priority": "P3"}, {"assignee": 7}),
        ({"status": "open", "priority": "P3"}, {"priority": "P3"}),
        ({"status": "open", "priority": "P3"}, {}),
    ],
)
def test_changes_that_are_refused(ticket, change):
    with pytest.raises(DomainError):
        domain.validate_changes(ticket, change)


def test_roles():
    assert not User("sara").is_staff
    assert User("omar", ["agent"]).is_staff
    assert User("mona", ["manager"]).is_manager
