"""Run the whole service desk on a laptop, without an AWS account:  python -m dev.server

It serves web/ and runs the real Lambda code against an in-memory fake of AWS. A small loop plays the part of the
EventBridge Pipe, the rules, Step Functions and the SLA timers. Cognito is replaced by a "who am I" menu.
"""

import json
import mimetypes
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

PORT = 8080
os.environ.update(
    AWS_ACCESS_KEY_ID="local",
    AWS_SECRET_ACCESS_KEY="local",
    AWS_SESSION_TOKEN="local",
    AWS_REGION="eu-central-1",
    AWS_DEFAULT_REGION="eu-central-1",
    TABLE_NAME="desk",
    FILES_BUCKET="desk-files",
    TOPIC_ARN="arn:aws:sns:eu-central-1:123456789012:desk",
    SCHEDULE_GROUP="desk",
    SLA_MINUTES="P1=2,P2=30,P3=240,P4=1440",
)
os.environ.pop("AWS_PROFILE", None)

from moto import mock_aws  # noqa: E402

mock_aws().start()

from servicedesk import api, domain, store, workers  # noqa: E402
from servicedesk.aws import client, table  # noqa: E402
from tests.conftest import create_backend  # noqa: E402

WEB = Path(__file__).parent.parent / "web"
PEOPLE = {"sara": "", "omar": "[agent]", "mona": "[agent manager]"}
LOCK = threading.Lock()
ROUTES = [(route, re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", route) + "$")) for route in api.ROUTES]
handled, timers = set(), {}
fake_states = SimpleNamespace(
    exceptions=SimpleNamespace(TaskTimedOut=KeyError, InvalidToken=KeyError, TaskDoesNotExist=KeyError)
)


def decided(taskToken, output):
    workers.record_decision({"ticketId": taskToken, **json.loads(output)}, None)


fake_states.send_task_success = decided
api.client = lambda name: fake_states if name == "stepfunctions" else client(name)


def background():
    """What AWS does between two requests."""
    while True:
        time.sleep(0.3)
        with LOCK:
            events = [
                i for i in table().scan()["Items"] if i["SK"].startswith("EVENT#") and i["eventId"] not in handled
            ]
            for event in sorted(events, key=lambda i: i["SK"]):
                handled.add(event["eventId"])
                if event["type"] in workers.SUBJECTS:
                    workers.notify(
                        {"Records": [{"messageId": "1", "body": json.dumps({"detail": event}, default=str)}]}, None
                    )
                if event["type"] == "created" and event["kind"] == "access":
                    workers.ask_approval({"ticketId": event["ticketId"], "token": event["ticketId"]}, None)
                timers[event["ticketId"]] = store.get_ticket(event["ticketId"])["dueAt"]
            for ticket_id, due in list(timers.items()):
                if due and due < domain.iso(domain.now()):
                    del timers[ticket_id]
                    workers.sla_due({"ticketId": ticket_id, "dueAt": due}, None)


class Handler(BaseHTTPRequestHandler):
    def answer(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def serve(self):
        url = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        if url.path == "/config.json":
            return self.answer(200, json.dumps({"dev": list(PEOPLE)}).encode())
        if not url.path.startswith("/api/"):
            file = (WEB / (url.path.lstrip("/") or "index.html")).resolve()
            if WEB.resolve() not in file.parents or not file.is_file():
                return self.answer(404, b"{}")
            kind = "text/javascript" if file.suffix == ".js" else mimetypes.guess_type(file.name)[0]
            return self.answer(200, file.read_bytes(), kind)
        user = self.headers.get("authorization", "").removeprefix("Bearer ")
        if user not in PEOPLE:
            return self.answer(401, b"{}")
        for route, pattern in ROUTES:
            if match := pattern.match(f"{self.command} {url.path}"):
                with LOCK:
                    result = api.handler(
                        {
                            "routeKey": route,
                            "pathParameters": match.groupdict(),
                            "body": body.decode(),
                            "queryStringParameters": dict(parse_qsl(url.query)) or None,
                            "requestContext": {
                                "authorizer": {"jwt": {"claims": {"username": user, "cognito:groups": PEOPLE[user]}}}
                            },
                        },
                        SimpleNamespace(aws_request_id="local"),
                    )
                return self.answer(result["statusCode"], result["body"].encode())
        return self.answer(404, b"{}")

    do_GET = do_POST = do_PATCH = serve

    def log_message(self, *_args):
        pass


def seed():
    def user(name):
        return domain.User(name, PEOPLE[name].strip("[]").split())

    def new(name, title, description, **fields):
        return store.create_ticket(user(name), {"title": title, "description": description, **fields})["id"]

    new(
        "sara",
        "VPN drops every ten minutes",
        "Since this morning the VPN disconnects and I lose the ERP session.",
        category="network",
        priority="P1",
    )
    second = new(
        "sara",
        "Printer on floor 3 prints blank pages",
        "Toner was replaced yesterday.",
        category="hardware",
        priority="P3",
    )
    store.update_ticket(second, user("omar"), {"assignee": "omar", "status": "in_progress"})
    store.add_comment(second, user("omar"), "The drum unit is worn out. A new one arrives tomorrow.")
    new(
        "sara",
        "Access to the finance share",
        "I join the month-end closing team on Sunday.",
        kind="access",
        category="account",
        priority="P2",
    )
    new(
        "omar",
        "Laptop for the new site engineer",
        "Starts on the 1st, needs AutoCAD.",
        category="hardware",
        priority="P4",
    )
    new(
        "sara",
        "Outlook asks for the password in a loop",
        "Started after I changed my password.",
        category="account",
        priority="P2",
    )


if __name__ == "__main__":
    create_backend()
    seed()
    threading.Thread(target=background, daemon=True).start()
    print(f"http://localhost:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
