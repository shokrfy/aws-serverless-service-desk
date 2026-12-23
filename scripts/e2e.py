"""End-to-end test of a deployed service desk, through CloudFront, as four different people.

python scripts/e2e.py
"""

import sys
import time
import traceback
import urllib.request
import uuid
from datetime import UTC, datetime

import boto3
from desk import Desk, http, report, wait_for

results = []


def check(name):
    """Run the function now and record how it went. A failure does not stop the other checks."""

    def run(function):
        start = time.monotonic()
        try:
            detail, passed = function() or "", True
        except Exception as error:  # noqa: BLE001
            traceback.print_exc()
            detail, passed = f"{type(error).__name__}: {error}", False
        results.append(("pass" if passed else "**FAIL**", name, detail, f"{time.monotonic() - start:.1f}s"))
        print(*results[-1], sep=" | ", flush=True)

    return run


def expect(actual, wanted, what=""):
    assert actual == wanted, f"{what} expected {wanted}, got {actual}"


def upload(target, content, content_type):
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\ncontent-disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        for k, v in target["fields"].items()
    ]
    head = (
        f'--{boundary}\r\ncontent-disposition: form-data; name="file"; filename="f"\r\n'
        f"content-type: {content_type}\r\n\r\n"
    )
    body = "".join(parts).encode() + head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return http("POST", target["url"], body, {"content-type": f"multipart/form-data; boundary={boundary}"})[0]


def run(desk):
    sara, nour = desk.user("sara"), desk.user("nour")
    omar, mona = desk.user("omar", "agent"), desk.user("mona", "agent", "manager")
    urgent = sara.ticket("Core switch is down", priority="P1")  # its SLA runs out while the other checks run

    @check("The site is served with a strict browser policy")
    def _():
        with urllib.request.urlopen(desk.url, timeout=20) as page:
            policy = page.headers["content-security-policy"]
            assert "default-src 'none'" in policy
            assert "unsafe" not in policy
            assert page.headers["strict-transport-security"]

    @check("The site bucket cannot be read around CloudFront")
    def _():
        bucket = desk.out["site_bucket"]
        expect(
            http("GET", f"https://{bucket}.s3.{boto3.session.Session().region_name}.amazonaws.com/index.html")[0], 403
        )

    @check("No token, or a made-up token, gets a 401")
    def _():
        expect(http("GET", f"{desk.url}/api/tickets")[0], 401)
        expect(http("GET", f"{desk.url}/api/tickets", headers={"authorization": "Bearer a.b.c"})[0], 401)

    @check("Quotes, markup and Arabic survive the whole event pipeline")
    def _():
        title = 'Printer says "PC LOAD LETTER" <b>\\ الطابعة'
        ticket = sara.ticket(title)
        expect(sara.call("GET", f"/tickets/{ticket['id']}")[1]["title"], title)
        seconds = wait_for("the notification", lambda: desk.notified(ticket["id"]), 60, 0.5)
        return f"notified {seconds:.1f}s after the ticket was saved"

    @check("People see only their own tickets, IT sees the queue")
    def _():
        expect(nour.call("GET", f"/tickets/{urgent['id']}")[0], 404, "another employee:")
        expect(nour.call("GET", "/tickets?status=open")[0], 403, "queue as employee:")
        assert urgent["id"] in [t["id"] for t in omar.call("GET", "/tickets?status=open")[1]["items"]]

    @check("Two people editing the same ticket: the second one is told, nothing is lost")
    def _():
        ticket = sara.ticket("Laptop fan is loud")
        path = f"/tickets/{ticket['id']}"
        expect(omar.call("PATCH", path, {"assignee": omar.name, "version": 1})[0], 200)
        expect(mona.call("PATCH", path, {"assignee": mona.name, "version": 1})[0], 409)
        expect(omar.call("GET", path)[1]["assignee"], omar.name)

    @check("An access request waits for a manager, then opens")
    def _():
        path = f"/tickets/{sara.ticket('Finance share', kind='access')['id']}"
        expect(omar.call("POST", f"{path}/decision", {"decision": "approved"})[0], 403, "agent approving:")
        ready = wait_for(
            "the workflow", lambda: mona.call("POST", f"{path}/decision", {"decision": "approved"})[0] == 202
        )
        applied = wait_for("the approval", lambda: sara.call("GET", path)[1]["status"] == "open", 30, 0.5)
        assert sara.call("GET", path)[1]["dueAt"], "the SLA clock must start at approval"
        expect(mona.call("POST", f"{path}/decision", {"decision": "rejected"})[0], 409, "deciding twice:")
        return f"workflow ready in {ready:.1f}s, approval applied in {applied:.1f}s"

    @check("Attachments go straight to S3, which enforces type and size")
    def _():
        path = f"/tickets/{urgent['id']}"
        content = b"switch log\n" * 1000
        file = {"name": "switch.txt", "contentType": "text/plain"}
        _, answer = sara.call("POST", f"{path}/files", file)
        expect(upload(answer["upload"], content, "text/plain"), 204, "upload:")
        wait_for("the file to be listed", lambda: sara.call("GET", path)[1]["files"], 30)
        link = sara.call("GET", f"{path}/files/{answer['fileId']}")[1]["url"]
        expect(http("GET", link)[1], content, "download:")
        expect(nour.call("GET", f"{path}/files/{answer['fileId']}")[0], 404, "another employee:")
        too_big = sara.call("POST", f"{path}/files", file)[1]["upload"]
        expect(upload(too_big, b"x" * (5 * 1024 * 1024 + 1), "text/plain"), 400, "6 MB file:")
        expect(sara.call("POST", f"{path}/files", {"name": "x.exe", "contentType": "application/x-msdownload"})[0], 400)

    @check("A ticket past its SLA is marked on time")
    def _():
        path = f"/tickets/{urgent['id']}"
        wait_for("the SLA breach", lambda: omar.call("GET", path)[1]["breached"], 300, 3)
        event = next(e for e in omar.call("GET", path)[1]["history"] if e["type"] == "sla_breached")
        late = datetime.fromisoformat(event["at"]) - datetime.fromisoformat(urgent["dueAt"])
        assert late.total_seconds() >= 0, "marked too early"
        return f"marked {late.total_seconds():.1f}s after the deadline ({datetime.now(UTC):%Y-%m-%d})"

    @check("Nothing ended up in the dead letter queue")
    def _():
        attributes = boto3.client("sqs").get_queue_attributes(
            QueueUrl=desk.test["dead_letter"], AttributeNames=["ApproximateNumberOfMessages"]
        )["Attributes"]
        expect(attributes["ApproximateNumberOfMessages"], "0")


if __name__ == "__main__":
    with Desk() as service_desk:
        run(service_desk)
    report("End-to-end test", results, ("", "Check", "Detail", "Time"))
    sys.exit(any(row[0] != "pass" for row in results))
