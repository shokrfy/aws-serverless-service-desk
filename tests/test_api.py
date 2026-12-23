import boto3
import pytest

from servicedesk import api, store, workers

from .conftest import outbox


def test_me(call):
    assert call("mona", "GET /api/me") == (200, {"name": "mona", "groups": ["agent", "manager"]})


def test_ticket_life(call, ticket):
    t = ticket(priority="P2")
    assert (t["id"], t["status"], t["requester"], t["version"]) == ("SD-1001", "open", "sara", 1)
    for status in ("in_progress", "resolved", "closed"):
        code, t = call("omar", "PATCH /api/tickets/{id}", {"status": status, "version": t["version"]}, id=t["id"])
        assert (code, t["status"]) == (200, status)
    _, full = call("sara", "GET /api/tickets/{id}", id=t["id"])
    assert [h["type"] for h in full["history"]] == ["created", "updated", "resolved", "updated"]


def test_numbers_are_unique_and_in_order(ticket):
    assert [ticket()["id"] for _ in range(5)] == [f"SD-{n}" for n in range(1001, 1006)]


def test_index_keys_never_leave_the_api(call, ticket):
    ticket()
    _, page = call("sara", "GET /api/tickets")
    assert not [k for k in page["items"][0] if "PK" in k or "SK" in k]


class TestAccessControl:
    def test_a_colleague_gets_404_not_403(self, call, ticket):
        t = ticket()
        assert call("nour", "GET /api/tickets/{id}", id=t["id"])[0] == 404
        assert call("nour", "POST /api/tickets/{id}/comments", {"text": "hi"}, id=t["id"])[0] == 404
        assert call("nour", "GET /api/tickets/{id}/files/{fileId}", id=t["id"], fileId="x")[0] == 404

    def test_staff_only(self, call, ticket):
        t = ticket()
        assert call("sara", "PATCH /api/tickets/{id}", {"priority": "P1"}, id=t["id"])[0] == 403
        assert call("sara", "GET /api/tickets", query={"status": "open"})[0] == 403
        assert call("sara", "GET /api/stats")[0] == 403

    def test_a_cursor_cannot_be_moved_to_another_users_list(self, call, ticket):
        for _ in range(3):
            ticket("sara")
        cursor = store.list_mine(api.domain.User("sara"), limit=1)["cursor"]
        assert call("nour", "GET /api/tickets", query={"cursor": cursor})[0] == 400


class TestQueue:
    def test_most_urgent_first(self, call, ticket):
        for priority in ("P4", "P1", "P3"):
            ticket(priority=priority)
        _, page = call("omar", "GET /api/tickets", query={"status": "open"})
        assert [t["priority"] for t in page["items"]] == ["P1", "P3", "P4"]

    def test_paging_returns_everything_once(self, ticket):
        ids = {ticket()["id"] for _ in range(5)}
        seen, cursor = [], None
        while True:
            page = store.list_queue("open", limit=2, cursor=cursor)
            seen += [t["id"] for t in page["items"]]
            cursor = page["cursor"]
            if not cursor:
                break
        assert sorted(seen) == sorted(ids)

    @pytest.mark.parametrize("query", [{"status": "nope"}, {"status": "open", "cursor": "!!"}])
    def test_bad_queries(self, call, query):
        assert call("omar", "GET /api/tickets", query=query)[0] == 400

    def test_stats(self, call, ticket):
        ticket(priority="P1")
        t = ticket()
        call("omar", "PATCH /api/tickets/{id}", {"assignee": "omar", "status": "in_progress"}, id=t["id"])
        ticket(kind="access")
        _, s = call("omar", "GET /api/stats")
        assert s["byStatus"] == {"pending_approval": 1, "open": 1, "in_progress": 1, "waiting": 0}
        assert (s["byPriority"]["P1"], s["unassigned"], s["breached"]) == (1, 2, 0)


class TestConcurrency:
    def test_stale_version_is_refused(self, call, ticket):
        t = ticket()
        assert call("omar", "PATCH /api/tickets/{id}", {"assignee": "omar", "version": 1}, id=t["id"])[0] == 200
        assert call("mona", "PATCH /api/tickets/{id}", {"assignee": "mona", "version": 1}, id=t["id"])[0] == 409

    def test_lost_race_writes_neither_ticket_nor_event(self, ticket):
        """Two people read version 1 at the same moment. The second write must leave no trace, not even an event."""
        t = ticket()
        stale = store._load(t["id"])
        store.add_comment(t["id"], api.domain.User("sara"), "first")
        before = len(outbox())
        with pytest.raises(api.domain.DomainError) as lost:
            store._save(stale, {"status": "resolved"}, "resolved", "omar")
        assert lost.value.status == 409
        assert len(outbox()) == before
        assert store.get_ticket(t["id"])["status"] == "open"


class TestFiles:
    def test_upload_and_download(self, call, ticket):
        t = ticket()
        code, new = call(
            "sara", "POST /api/tickets/{id}/files", {"name": 'log"; x=.txt', "contentType": "text/plain"}, id=t["id"]
        )
        assert code == 201
        assert new["upload"]["fields"]["key"] == f"{t['id']}/{new['fileId']}"
        assert new["upload"]["url"] == "https://desk-files.s3.eu-central-1.amazonaws.com/"
        # Not listed until S3 says the object really arrived.
        assert call("sara", "GET /api/tickets/{id}", id=t["id"])[1]["files"] == []
        event = {"detail": {"object": {"key": f"{t['id']}/{new['fileId']}", "size": 42}}}
        assert workers.file_uploaded(event, None) is True
        files = call("sara", "GET /api/tickets/{id}", id=t["id"])[1]["files"]
        assert (files[0]["name"], files[0]["size"]) == ("log__ x_.txt", 42)
        code, link = call("omar", "GET /api/tickets/{id}/files/{fileId}", id=t["id"], fileId=new["fileId"])
        assert code == 200
        assert "attachment" in link["url"]

    def test_unknown_upload_is_ignored(self):
        assert workers.file_uploaded({"detail": {"object": {"key": "SD-1/x", "size": 1}}}, None) is False

    @pytest.mark.parametrize(
        "body",
        [
            {"name": "a.exe", "contentType": "application/x-msdownload"},
            {"name": "a.html", "contentType": "text/html"},
            {"contentType": "text/plain"},
        ],
    )
    def test_refused_types(self, call, ticket, body):
        assert call("sara", "POST /api/tickets/{id}/files", body, id=ticket()["id"])[0] == 400


class TestErrors:
    @pytest.mark.parametrize("body", ["{not json", "[1]"])
    def test_bad_bodies(self, call, body):
        assert call("sara", "POST /api/tickets", body)[0] == 400

    def test_a_crash_tells_the_caller_nothing_but_the_request_id(self, call, monkeypatch, capsys):
        def boom(*_a, **_k):
            raise RuntimeError("secret table name")

        monkeypatch.setattr(store, "list_mine", boom)
        assert call("sara", "GET /api/tickets") == (500, {"error": "internal error", "requestId": "req-1"})
        assert "secret table name" in capsys.readouterr().out

    def test_unexpected_database_error_is_not_reported_as_a_conflict(self, ticket, monkeypatch):
        t = ticket()
        boto3.client("dynamodb").delete_table(TableName="desk")
        with pytest.raises(Exception, match="ResourceNotFound|not found"):
            store.get_ticket(t["id"])


def test_comments_are_written_to_history(call, ticket):
    t = ticket()
    assert call("omar", "POST /api/tickets/{id}/comments", {"text": " looking "}, id=t["id"])[0] == 201
    assert call("sara", "GET /api/tickets/{id}", id=t["id"])[1]["history"][-1]["data"] == {"text": "looking"}
