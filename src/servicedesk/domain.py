"""Business rules. No AWS calls in this file, so every rule can be tested on its own."""

import os
from datetime import UTC, datetime, timedelta

PRIORITIES = ("P1", "P2", "P3", "P4")
KINDS = ("incident", "access")
CATEGORIES = ("hardware", "software", "network", "account", "other")
ACTIVE = ("pending_approval", "open", "in_progress", "waiting")
STATUSES = ACTIVE + ("resolved", "closed", "rejected")

# Which status an agent may move a ticket to. pending_approval is missing on purpose:
# only the approval workflow can take a ticket out of it.
TRANSITIONS = {
    "open": {"in_progress", "waiting", "resolved"},
    "in_progress": {"open", "waiting", "resolved"},
    "waiting": {"in_progress", "resolved"},
    "resolved": {"in_progress", "closed"},
}
DEFAULT_SLA = "P1=240,P2=480,P3=1440,P4=4320"


class DomainError(Exception):
    """A request that breaks a rule. `status` is the HTTP status the API answers with."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class User:
    def __init__(self, name, groups=()):
        self.name = name
        self.groups = frozenset(groups)

    @property
    def is_manager(self):
        return "manager" in self.groups

    @property
    def is_staff(self):
        return bool(self.groups & {"agent", "manager"})


def now():
    return datetime.now(UTC)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def sla_minutes(priority):
    table = dict(pair.split("=") for pair in os.environ.get("SLA_MINUTES", DEFAULT_SLA).split(","))
    return int(table[priority])


def due_at(priority, start=None):
    return iso((start or now()) + timedelta(minutes=sla_minutes(priority)))


def _text(data, field, longest):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise DomainError(f"{field} is required")
    value = value.strip()
    if len(value) > longest:
        raise DomainError(f"{field} is longer than {longest} characters")
    return value


def _choice(data, field, allowed, default=None):
    value = data.get(field, default)
    if value not in allowed:
        raise DomainError(f"{field} must be one of: {', '.join(allowed)}")
    return value


def validate_new_ticket(data):
    return {
        "title": _text(data, "title", 120),
        "description": _text(data, "description", 4000),
        "kind": _choice(data, "kind", KINDS, "incident"),
        "category": _choice(data, "category", CATEGORIES, "other"),
        "priority": _choice(data, "priority", PRIORITIES, "P3"),
    }


def validate_comment(data):
    return _text(data, "text", 2000)


def validate_changes(ticket, data):
    """Return only the fields that really change, or raise."""
    changes = {}
    if "status" in data:
        target = _choice(data, "status", STATUSES)
        if target != ticket["status"]:
            if target not in TRANSITIONS.get(ticket["status"], ()):
                raise DomainError(f"cannot move a ticket from {ticket['status']} to {target}", 409)
            changes["status"] = target
    if "priority" in data:
        target = _choice(data, "priority", PRIORITIES)
        if target != ticket["priority"]:
            if ticket["status"] not in ACTIVE:
                raise DomainError("priority can only change while the ticket is active", 409)
            changes["priority"] = target
    if "assignee" in data:
        target = data["assignee"] or ""
        if not isinstance(target, str) or len(target) > 128:
            raise DomainError("assignee is not valid")
        if target != ticket.get("assignee", ""):
            changes["assignee"] = target
    if not changes:
        raise DomainError("nothing to change")
    return changes


def can_view(user, ticket):
    return user.is_staff or ticket["requester"] == user.name


def check_decision(user, ticket):
    if not user.is_manager:
        raise DomainError("only a manager can decide on an access request", 403)
    if ticket["requester"] == user.name:
        raise DomainError("you cannot approve your own request", 403)
    if ticket["status"] != "pending_approval":
        raise DomainError("this request is not waiting for approval", 409)
