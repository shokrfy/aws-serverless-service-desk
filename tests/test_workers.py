import json
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError

from servicedesk import api, domain, store, workers

from .conftest import outbox


def message(detail, n=0):
    return {"messageId": f"m{n}", "body": json.dumps({"detail": detail})}


def last_event():
    return {k: v for k, v in outbox()[-1].items() if k not in ("PK", "SK")}


def timer(name):
    return boto3.client("scheduler").get_schedule(Name=name, GroupName="desk")


class TestNotifications:
    @pytest.fixture
    def sent(self, monkeypatch):
        sent = []
        monkeypatch.setattr(workers, "client", lambda _n: SimpleNamespace(publish=lambda **k: sent.append(k)))
        return sent

    def test_duplicate_delivery_sends_one_message(self, ticket, sent):
        ticket(priority="P1")
        record = message(last_event())
        assert workers.notify({"Records": [record, record]}, None) == {"batchItemFailures": []}
        assert [s["Subject"] for s in sent] == ["[SD-1001] New ticket"]

    def test_access_request_asks_for_approval(self, ticket, sent):
        ticket(kind="access")
        workers.notify({"Records": [message(last_event())]}, None)
        assert sent[0]["Subject"] == "[SD-1001] Approval needed"

    def test_one_bad_message_does_not_block_the_others(self, ticket, sent):
        ticket()
        batch = {"Records": [{"messageId": "bad", "body": "{"}, message(last_event(), 1)]}
        assert workers.notify(batch, None) == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
        assert len(sent) == 1

    def test_a_failed_send_is_retried_not_taken_for_a_duplicate(self, ticket, monkeypatch):
        ticket()
        record, calls = message(last_event()), []

        def publish(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("SNS is down")

        monkeypatch.setattr(workers, "client", lambda _n: SimpleNamespace(publish=publish))
        assert workers.notify({"Records": [record]}, None)["batchItemFailures"]
        assert not workers.notify({"Records": [record]}, None)["batchItemFailures"]
        assert len(calls) == 2

    def test_real_publish_call_is_valid(self, ticket):
        ticket()
        assert workers.notify({"Records": [message(last_event())]}, None) == {"batchItemFailures": []}


class TestSla:
    def test_timer_is_set_moved_and_removed(self, call, ticket):
        t = ticket(priority="P4")
        assert workers.plan_sla({"detail": last_event()}, None) == "timer set"
        first = timer(t["id"])
        assert json.loads(first["Target"]["Input"]) == {"ticketId": t["id"], "dueAt": t["dueAt"]}

        call("omar", "PATCH /api/tickets/{id}", {"priority": "P1"}, id=t["id"])
        workers.plan_sla({"detail": last_event()}, None)
        assert timer(t["id"])["ScheduleExpression"] != first["ScheduleExpression"]

        call("omar", "PATCH /api/tickets/{id}", {"status": "resolved"}, id=t["id"])
        assert workers.plan_sla({"detail": last_event()}, None) == "no timer"
        with pytest.raises(ClientError):
            timer(t["id"])

    def test_breach_is_marked_once(self, ticket):
        t = ticket()
        event = {"ticketId": t["id"], "dueAt": t["dueAt"]}
        assert workers.sla_due(event, None) is True
        assert workers.sla_due(event, None) is False
        assert [e["type"] for e in outbox()] == ["created", "sla_breached"]

    def test_a_timer_from_an_old_plan_does_nothing(self, call, ticket):
        t = ticket(priority="P1")
        call("omar", "PATCH /api/tickets/{id}", {"priority": "P4"}, id=t["id"])
        assert workers.sla_due({"ticketId": t["id"], "dueAt": t["dueAt"]}, None) is False


class TestApproval:
    @pytest.fixture
    def workflow(self, monkeypatch):
        """Stands in for Step Functions: it remembers the answer and can refuse it like the real service."""

        class Gone(Exception):
            pass

        fake = SimpleNamespace(
            answers=[],
            fail=False,
            exceptions=SimpleNamespace(TaskTimedOut=Gone, InvalidToken=Gone, TaskDoesNotExist=Gone),
        )

        def send_task_success(taskToken, output):
            if fake.fail:
                raise Gone
            fake.answers.append((taskToken, json.loads(output)))

        fake.send_task_success = send_task_success
        real = api.client
        monkeypatch.setattr(api, "client", lambda n: fake if n == "stepfunctions" else real(n))
        return fake

    def decide(self, call, user, t, decision="approved"):
        return call(user, "POST /api/tickets/{id}/decision", {"decision": decision}, id=t["id"])[0]

    def test_approved(self, call, ticket, workflow):
        t = ticket(kind="access", priority="P2")
        assert (t["status"], t["dueAt"]) == ("pending_approval", "")
        assert self.decide(call, "mona", t) == 409  # the workflow has not stored its token yet
        workers.ask_approval({"ticketId": t["id"], "token": "tok"}, None)
        assert self.decide(call, "mona", t) == 202
        assert workflow.answers == [("tok", {"decision": "approved", "by": "mona"})]
        record = {"ticketId": t["id"], "decision": "approved", "by": "mona"}
        assert workers.record_decision(record, None) == {"status": "open"}
        assert workers.record_decision(record, None) == {"status": "open"}  # a retry changes nothing
        assert [e["type"] for e in outbox()] == ["created", "approved"]
        assert store.get_ticket(t["id"])["dueAt"]

    @pytest.mark.parametrize("decision", ["rejected", "expired"])
    def test_not_approved(self, ticket, decision):
        t = ticket(kind="access")
        workers.record_decision({"ticketId": t["id"], "decision": decision, "by": "system"}, None)
        assert store.get_ticket(t["id"])["status"] == "rejected"

    def test_who_may_decide(self, call, ticket, workflow):
        t = ticket(kind="access")
        assert self.decide(call, "sara", t) == 403
        assert self.decide(call, "omar", t) == 403
        assert self.decide(call, "mona", ticket("mona", kind="access")) == 403  # own request
        assert self.decide(call, "mona", ticket()) == 409  # an incident needs no approval
        assert self.decide(call, "mona", t, "maybe") == 400

    def test_expired_workflow(self, call, ticket, workflow):
        t = ticket(kind="access")
        workers.ask_approval({"ticketId": t["id"], "token": "tok"}, None)
        workflow.fail = True
        assert self.decide(call, "mona", t) == 409

    def test_the_task_token_is_never_returned(self, call, ticket):
        t = ticket(kind="access")
        workers.ask_approval({"ticketId": t["id"], "token": "very-secret"}, None)
        assert "very-secret" not in json.dumps(call("mona", "GET /api/tickets/{id}", id=t["id"])[1])


def test_missing_token():
    with pytest.raises(domain.DomainError):
        store.get_task_token("SD-1")
