"""Single-table DynamoDB access.

PK               SK                     what
TICKET#SD-1001   META                   the ticket
TICKET#SD-1001   EVENT#<time>#<id>      one line of history; also the outbox (see below)
TICKET#SD-1001   FILE#<id>              attachment metadata
TICKET#SD-1001   APPROVAL               Step Functions task token, never returned by the API
COUNTER          TICKET                 last ticket number
SEEN#<event id>  SEEN                   idempotency marker with a TTL

GSI1  USER#<name>      / createdAt              "my tickets", newest first
GSI2  STATUS#<status>  / <priority>#<dueAt>     work queue, most urgent first

Every change writes the ticket and its EVENT item in one transaction. DynamoDB Streams and an
EventBridge Pipe publish the EVENT items, so an event can never be lost or sent for a change that failed.
"""

import base64
import json
import time
import uuid

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from . import domain
from .aws import client, table

_serialize = TypeSerializer().serialize
HIDDEN = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK"}


def _pk(ticket_id):
    return f"TICKET#{ticket_id}"


def _low(item):
    return {k: _serialize(v) for k, v in item.items()}


def _public(item):
    return {k: int(v) if k in ("version", "size") else v for k, v in item.items() if k not in HIDDEN}


def _queue_keys(ticket):
    return {"GSI2PK": f"STATUS#{ticket['status']}", "GSI2SK": f"{ticket['priority']}#{ticket.get('dueAt') or '9999'}"}


def _event(ticket, kind, actor, moment, **data):
    event_id = uuid.uuid4().hex
    return {
        "PK": _pk(ticket["id"]),
        "SK": f"EVENT#{moment}#{event_id[:8]}",
        "eventId": event_id,
        "type": kind,
        "ticketId": ticket["id"],
        "actor": actor,
        "at": moment,
        "title": ticket["title"],
        "requester": ticket["requester"],
        "kind": ticket["kind"],
        "priority": ticket["priority"],
        "dueAt": ticket.get("dueAt", ""),
        "data": json.dumps(data),
    }


def _write(ticket, event, expected_version=None):
    name = table().name
    put = {"TableName": name, "Item": _low(ticket)}
    if expected_version is None:
        put["ConditionExpression"] = "attribute_not_exists(PK)"
    else:
        put["ConditionExpression"] = "version = :v"
        put["ExpressionAttributeValues"] = {":v": {"N": str(expected_version)}}
    try:
        client("dynamodb").transact_write_items(
            TransactItems=[{"Put": put}, {"Put": {"TableName": name, "Item": _low(event)}}]
        )
    except ClientError as error:
        if error.response["Error"]["Code"] in ("TransactionCanceledException", "TransactionConflictException"):
            raise domain.DomainError("somebody else changed this ticket, reload it and try again", 409) from error
        raise


def create_ticket(user, data):
    fields = domain.validate_new_ticket(data)
    number = table().update_item(
        Key={"PK": "COUNTER", "SK": "TICKET"},
        UpdateExpression="ADD lastNumber :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )["Attributes"]["lastNumber"]
    moment = domain.iso(domain.now())
    needs_approval = fields["kind"] == "access"
    ticket = {
        **fields,
        "id": f"SD-{1000 + int(number)}",
        "requester": user.name,
        "assignee": "",
        "status": "pending_approval" if needs_approval else "open",
        # The clock of an access request starts when it is approved, not while it waits for a manager.
        "dueAt": "" if needs_approval else domain.due_at(fields["priority"]),
        "breached": False,
        "createdAt": moment,
        "updatedAt": moment,
        "version": 1,
    }
    ticket.update(PK=_pk(ticket["id"]), SK="META", GSI1PK=f"USER#{user.name}", GSI1SK=moment, **_queue_keys(ticket))
    _write(ticket, _event(ticket, "created", user.name, moment))
    return _public(ticket)


def _load(ticket_id):
    item = table().get_item(Key={"PK": _pk(ticket_id), "SK": "META"}, ConsistentRead=True).get("Item")
    if not item:
        raise domain.DomainError("ticket not found", 404)
    return item


def get_ticket(ticket_id):
    return _public(_load(ticket_id))


def get_history(ticket_id):
    pages = table().query(
        KeyConditionExpression=Key("PK").eq(_pk(ticket_id)) & Key("SK").begins_with("EVENT#"), Limit=200
    )["Items"]
    return [{"type": e["type"], "actor": e["actor"], "at": e["at"], "data": json.loads(e["data"])} for e in pages]


def get_files(ticket_id):
    items = table().query(KeyConditionExpression=Key("PK").eq(_pk(ticket_id)) & Key("SK").begins_with("FILE#"))["Items"]
    return [_public(i) for i in items if i["state"] == "ready"]


def _save(item, changes, kind, actor, **data):
    moment = domain.iso(domain.now())
    version = int(item["version"])
    item = {**item, **changes, "updatedAt": moment, "version": version + 1}
    item.update(_queue_keys(item))
    _write(item, _event(item, kind, actor, moment, **data), expected_version=version)
    return _public(item)


def update_ticket(ticket_id, user, data):
    item = _load(ticket_id)
    if "version" in data and data["version"] != int(item["version"]):
        raise domain.DomainError("somebody else changed this ticket, reload it and try again", 409)
    changes = domain.validate_changes(item, data)
    shown = dict(changes)
    if "priority" in changes and item["status"] != "pending_approval":
        changes["dueAt"] = domain.due_at(changes["priority"])
        changes["breached"] = False
    kind = "resolved" if changes.get("status") == "resolved" else "updated"
    return _save(item, changes, kind, user.name, **shown)


def add_comment(ticket_id, user, text):
    item = _load(ticket_id)
    return _save(item, {}, "commented", user.name, text=text)


def record_decision(ticket_id, decision, actor):
    """Called by the workflow. A retry after success finds the ticket already decided and changes nothing."""
    item = _load(ticket_id)
    if item["status"] != "pending_approval":
        return _public(item)
    if decision == "approved":
        changes = {"status": "open", "dueAt": domain.due_at(item["priority"])}
    else:
        changes = {"status": "rejected"}
    return _save(item, changes, decision, actor)


def mark_breached(ticket_id, due):
    """True if this call marked the breach. False if the ticket was finished, re-planned or already marked."""
    item = _load(ticket_id)
    if item["status"] not in domain.ACTIVE or item["breached"] or item.get("dueAt") != due:
        return False
    _save(item, {"breached": True}, "sla_breached", "system")
    return True


def list_mine(user, limit=25, cursor=None):
    return _page("GSI1", "GSI1PK", f"USER#{user.name}", limit, cursor, newest_first=True)


def list_queue(status, limit=25, cursor=None):
    if status not in domain.STATUSES:
        raise domain.DomainError("unknown status")
    return _page("GSI2", "GSI2PK", f"STATUS#{status}", limit, cursor)


def _page(index, key, value, limit, cursor, newest_first=False):
    query = {
        "IndexName": index,
        "KeyConditionExpression": Key(key).eq(value),
        "Limit": limit,
        "ScanIndexForward": not newest_first,
    }
    if cursor:
        try:
            query["ExclusiveStartKey"] = json.loads(base64.urlsafe_b64decode(cursor))
        except ValueError as error:
            raise domain.DomainError("bad cursor") from error
        if query["ExclusiveStartKey"].get(key) != value:  # a cursor only works for the list it came from
            raise domain.DomainError("bad cursor")
    page = table().query(**query)
    last = page.get("LastEvaluatedKey")
    return {
        "items": [_public(i) for i in page["Items"]],
        "cursor": base64.urlsafe_b64encode(json.dumps(last).encode()).decode() if last else None,
    }


def stats():
    """Counts for the dashboard. It reads the active queues only, so closed history never slows it down."""
    result = {"byStatus": {}, "byPriority": dict.fromkeys(domain.PRIORITIES, 0), "breached": 0, "unassigned": 0}
    for status in domain.ACTIVE:
        query = {"IndexName": "GSI2", "KeyConditionExpression": Key("GSI2PK").eq(f"STATUS#{status}")}
        count = 0
        while True:
            page = table().query(**query)
            for item in page["Items"]:
                count += 1
                result["byPriority"][item["priority"]] += 1
                result["breached"] += bool(item["breached"])
                result["unassigned"] += not item["assignee"]
            if "LastEvaluatedKey" not in page:
                break
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        result["byStatus"][status] = count
    return result


def add_file(ticket_id, user, name, content_type):
    file_id = uuid.uuid4().hex[:12]
    table().put_item(
        Item={
            "PK": _pk(ticket_id),
            "SK": f"FILE#{file_id}",
            "fileId": file_id,
            "name": name,
            "contentType": content_type,
            "by": user.name,
            "at": domain.iso(domain.now()),
            "state": "pending",
        }
    )
    return file_id


def file_uploaded(ticket_id, file_id, size):
    try:
        table().update_item(
            Key={"PK": _pk(ticket_id), "SK": f"FILE#{file_id}"},
            UpdateExpression="SET #state = :ready, #size = :size",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#state": "state", "#size": "size"},
            ExpressionAttributeValues={":ready": "ready", ":size": size},
        )
        return True
    except client("dynamodb").exceptions.ConditionalCheckFailedException:
        return False


def save_task_token(ticket_id, token):
    table().put_item(Item={"PK": _pk(ticket_id), "SK": "APPROVAL", "token": token})


def get_task_token(ticket_id):
    item = table().get_item(Key={"PK": _pk(ticket_id), "SK": "APPROVAL"}, ConsistentRead=True).get("Item")
    if not item:
        raise domain.DomainError("the approval is still being prepared, try again in a moment", 409)
    return item["token"]


def first_time(event_id, days=3):
    """True the first time an event id is seen. SQS can deliver twice; a person should get one message."""
    try:
        table().put_item(
            Item={"PK": f"SEEN#{event_id}", "SK": "SEEN", "expiresAt": int(time.time()) + days * 86400},
            ConditionExpression="attribute_not_exists(PK)",
        )
        return True
    except client("dynamodb").exceptions.ConditionalCheckFailedException:
        return False


def forget(event_id):
    table().delete_item(Key={"PK": f"SEEN#{event_id}", "SK": "SEEN"})
