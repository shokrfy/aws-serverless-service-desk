"""The code and the infrastructure live in different languages. These tests stop them from drifting apart."""

import json
import re
from pathlib import Path

from servicedesk import api, domain, store, workers

TF = Path(__file__).parent.parent / "terraform"


def block(name, text):
    return re.search(rf"{name}\s*=\s*(?:toset\()?\[(.*?)\n?\s*\]", text, re.S).group(1)


def test_api_gateway_and_the_code_know_the_same_routes():
    assert set(re.findall(r'"([A-Z]+ /api[^"]*)"', block("routes", (TF / "api.tf").read_text()))) == set(api.ROUTES)


def test_every_handler_exists():
    for module, name in re.findall(r'handler = "servicedesk\.(\w+)\.(\w+)"', (TF / "functions.tf").read_text()):
        assert callable(getattr({"api": api, "workers": workers}[module], name))


def test_the_notify_rule_only_sends_types_that_have_a_subject():
    rule = re.search(r"notify = \{.*?type = \[(.*?)\]", (TF / "events.tf").read_text(), re.S).group(1)
    assert set(json.loads(f"[{rule}]")) == set(workers.SUBJECTS)


def test_the_pipe_publishes_only_fields_the_outbox_writes():
    fields = json.loads(f"[{re.search(r'for field in \[(.*?)\]', (TF / 'events.tf').read_text()).group(1)}]")
    moment = domain.iso(domain.now())
    event = store._event(
        {"id": "SD-1", "title": "t", "requester": "r", "kind": "incident", "priority": "P1"}, "created", "r", moment
    )
    assert set(fields) <= set(event)
