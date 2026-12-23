"""Everything that happens after the API has answered: notifications, SLA timers, approvals, attachments."""

import json
import os
from contextlib import suppress
from datetime import datetime, timedelta

from . import domain, log, store
from .aws import client

SUBJECTS = {
    "created": "New ticket",
    "approved": "Access request approved",
    "rejected": "Access request rejected",
    "expired": "Access request expired",
    "resolved": "Ticket resolved",
    "sla_breached": "SLA BREACHED",
}


def notify(event, _context):
    """SQS -> SNS. Only the failed messages go back to the queue; after 3 attempts they land in the DLQ."""
    failed = []
    for record in event["Records"]:
        try:
            detail = json.loads(record["body"])["detail"]
            if not store.first_time(detail["eventId"]):
                continue
            try:
                _publish(detail)
            except Exception:
                store.forget(detail["eventId"])  # so the retry is not mistaken for a duplicate
                raise
        except Exception as error:  # noqa: BLE001
            log.error("notification failed", messageId=record["messageId"], detail=str(error))
            failed.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failed}


def _publish(detail):
    subject = SUBJECTS[detail["type"]]
    if detail["type"] == "created" and detail["kind"] == "access":
        subject = "Approval needed"
    client("sns").publish(
        TopicArn=os.environ["TOPIC_ARN"],
        Subject=f"[{detail['ticketId']}] {subject}",
        Message=(
            f"{subject}: {detail['ticketId']} ({detail['priority']})\n{detail['title']}\n"
            f"Requester: {detail['requester']}   By: {detail['actor']}\nDue: {detail['dueAt'] or 'not started'}"
        ),
        MessageAttributes={
            "type": {"DataType": "String", "StringValue": detail["type"]},
            "priority": {"DataType": "String", "StringValue": detail["priority"]},
        },
    )
    log.info("notified", ticketId=detail["ticketId"], type=detail["type"])


def plan_sla(event, _context):
    """Keep exactly one EventBridge Scheduler timer per ticket, set to the moment its SLA runs out."""
    detail = event["detail"]
    ticket = store.get_ticket(detail["ticketId"])
    scheduler, group = client("scheduler"), os.environ["SCHEDULE_GROUP"]
    with suppress(scheduler.exceptions.ResourceNotFoundException):
        scheduler.delete_schedule(Name=ticket["id"], GroupName=group)
    if ticket["status"] not in domain.ACTIVE or not ticket["dueAt"] or ticket["breached"]:
        return "no timer"
    # Scheduler works in whole seconds: round up, so the timer never fires before the due time.
    when = datetime.fromisoformat(ticket["dueAt"].replace("Z", "+00:00")) + timedelta(seconds=1)
    scheduler.create_schedule(
        Name=ticket["id"],
        GroupName=group,
        ActionAfterCompletion="DELETE",
        ScheduleExpression=f"at({when.strftime('%Y-%m-%dT%H:%M:%S')})",
        FlexibleTimeWindow={"Mode": "OFF"},
        Target={
            "Arn": os.environ["SLA_DUE_ARN"],
            "RoleArn": os.environ["SCHEDULER_ROLE_ARN"],
            "Input": json.dumps({"ticketId": ticket["id"], "dueAt": ticket["dueAt"]}),
            "RetryPolicy": {"MaximumRetryAttempts": 5, "MaximumEventAgeInSeconds": 3600},
            "DeadLetterConfig": {"Arn": os.environ["DLQ_ARN"]},
        },
    )
    return "timer set"


def sla_due(event, _context):
    marked = store.mark_breached(event["ticketId"], event["dueAt"])
    if marked:
        log.metric("SlaBreached", ticketId=event["ticketId"])
    return marked


def ask_approval(event, _context):
    """The workflow pauses here, at no cost, until a manager answers through the API or the timeout passes."""
    store.save_task_token(event["ticketId"], event["token"])


def record_decision(event, _context):
    ticket = store.record_decision(event["ticketId"], event["decision"], event["by"])
    return {"status": ticket["status"]}


def file_uploaded(event, _context):
    found = event["detail"]["object"]
    ticket_id, file_id = found["key"].split("/", 1)
    return store.file_uploaded(ticket_id, file_id, found["size"])
