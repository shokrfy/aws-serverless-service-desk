"""HTTP API. API Gateway has already checked the JWT signature, expiry and audience before this code runs."""

import json
import os
import re

from . import domain, log, store
from .aws import client

MAX_FILE = 5 * 1024 * 1024
FILE_TYPES = ("image/png", "image/jpeg", "application/pdf", "text/plain")


def me(user, _event):
    return 200, {"name": user.name, "groups": sorted(user.groups)}


def list_tickets(user, event):
    query = event.get("queryStringParameters") or {}
    if "status" in query:
        if not user.is_staff:
            raise domain.DomainError("only IT staff can see the work queue", 403)
        return 200, store.list_queue(query["status"], cursor=query.get("cursor"))
    return 200, store.list_mine(user, cursor=query.get("cursor"))


def create_ticket(user, event):
    ticket = store.create_ticket(user, _body(event))
    log.metric("TicketsCreated", ticketId=ticket["id"], priority=ticket["priority"])
    return 201, ticket


def get_ticket(user, event):
    ticket = _visible(user, event)
    return 200, {**ticket, "history": store.get_history(ticket["id"]), "files": store.get_files(ticket["id"])}


def update_ticket(user, event):
    ticket = _visible(user, event)
    if not user.is_staff:
        raise domain.DomainError("only IT staff can change a ticket", 403)
    return 200, store.update_ticket(ticket["id"], user, _body(event))


def comment(user, event):
    ticket = _visible(user, event)
    return 201, store.add_comment(ticket["id"], user, domain.validate_comment(_body(event)))


def decide(user, event):
    ticket = _visible(user, event)
    domain.check_decision(user, ticket)
    decision = _body(event).get("decision")
    if decision not in ("approved", "rejected"):
        raise domain.DomainError("decision must be approved or rejected")
    states = client("stepfunctions")
    try:
        states.send_task_success(
            taskToken=store.get_task_token(ticket["id"]), output=json.dumps({"decision": decision, "by": user.name})
        )
    except (
        states.exceptions.TaskTimedOut,
        states.exceptions.InvalidToken,
        states.exceptions.TaskDoesNotExist,
    ) as error:
        raise domain.DomainError("this request was already decided or has expired", 409) from error
    return 202, {"id": ticket["id"], "decision": decision}


def new_file(user, event):
    ticket = _visible(user, event)
    data = _body(event)
    name = re.sub(r"[^\w.\- ]", "_", str(data.get("name", "")))[-100:].strip()
    if not name:
        raise domain.DomainError("name is required")
    if data.get("contentType") not in FILE_TYPES:
        raise domain.DomainError(f"allowed file types: {', '.join(FILE_TYPES)}")
    file_id = store.add_file(ticket["id"], user, name, data["contentType"])
    # The browser uploads straight to S3. S3 itself enforces the type and the size limit signed in here.
    upload = client("s3").generate_presigned_post(
        os.environ["FILES_BUCKET"],
        f"{ticket['id']}/{file_id}",
        Fields={"Content-Type": data["contentType"]},
        Conditions=[{"Content-Type": data["contentType"]}, ["content-length-range", 1, MAX_FILE]],
        ExpiresIn=300,
    )
    return 201, {"fileId": file_id, "upload": upload}


def get_file(user, event):
    ticket = _visible(user, event)
    wanted = event["pathParameters"]["fileId"]
    found = next((f for f in store.get_files(ticket["id"]) if f["fileId"] == wanted), None)
    if not found:
        raise domain.DomainError("file not found", 404)
    url = client("s3").generate_presigned_url(
        "get_object",
        ExpiresIn=60,
        Params={
            "Bucket": os.environ["FILES_BUCKET"],
            "Key": f"{ticket['id']}/{wanted}",
            # Always a download: an uploaded file is never rendered as a page.
            "ResponseContentDisposition": f'attachment; filename="{found["name"]}"',
        },
    )
    return 200, {"url": url}


def stats(user, _event):
    if not user.is_staff:
        raise domain.DomainError("only IT staff can see the dashboard", 403)
    return 200, store.stats()


ROUTES = {
    "GET /api/me": me,
    "GET /api/stats": stats,
    "GET /api/tickets": list_tickets,
    "POST /api/tickets": create_ticket,
    "GET /api/tickets/{id}": get_ticket,
    "PATCH /api/tickets/{id}": update_ticket,
    "POST /api/tickets/{id}/comments": comment,
    "POST /api/tickets/{id}/decision": decide,
    "POST /api/tickets/{id}/files": new_file,
    "GET /api/tickets/{id}/files/{fileId}": get_file,
}


def _user(event):
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    # API Gateway flattens the groups list into the text "[agent manager]".
    return domain.User(claims["username"], claims.get("cognito:groups", "").strip("[]").split())


def _body(event):
    try:
        data = json.loads(event.get("body") or "{}")
    except ValueError as error:
        raise domain.DomainError("the body is not valid JSON") from error
    if not isinstance(data, dict):
        raise domain.DomainError("the body must be a JSON object")
    return data


def _visible(user, event):
    ticket = store.get_ticket(event["pathParameters"]["id"])
    if not domain.can_view(user, ticket):
        # 404, not 403: a user should not learn which ticket numbers exist.
        raise domain.DomainError("ticket not found", 404)
    return ticket


def handler(event, context):
    route = event["routeKey"]
    try:
        status, body = ROUTES[route](_user(event), event)
    except domain.DomainError as error:
        status, body = error.status, {"error": str(error)}
    except Exception as error:  # noqa: BLE001 - the caller gets a request id, the details stay in the log
        log.error(
            "unhandled", route=route, requestId=context.aws_request_id, type=type(error).__name__, detail=str(error)
        )
        log.metric("ApiFaults", route=route)
        status, body = 500, {"error": "internal error", "requestId": context.aws_request_id}
    log.info("request", route=route, status=status, requestId=context.aws_request_id)
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body, default=str),
    }
