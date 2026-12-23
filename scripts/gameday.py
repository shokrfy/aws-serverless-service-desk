"""Break the deployed service desk on purpose and measure what happens.

python scripts/gameday.py load | outage | bad-release | restore
"""

import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import boto3
import release
from desk import Desk, report, wait_for


def load(desk):
    """Normal office traffic, then a flood. The flood must be refused cheaply, not served or turned into errors."""
    out = Path(os.environ.get("RUNNER_TEMP", ".")) / "k6.json"
    env = {
        "SITE": desk.url,
        "EMPLOYEE": desk.user("load").token,
        "AGENT": desk.user("agent", "agent").token,
        "OUT": str(out),
    }
    script = Path(__file__).with_name("load.js")
    code = subprocess.run(["k6", "run", "--quiet", str(script)], env={**os.environ, **env}).returncode
    metrics = {name: metric["values"] for name, metric in json.loads(out.read_text())["metrics"].items()}
    normal, flood = metrics["http_req_duration{scenario:office}"], metrics["http_reqs{scenario:flood}"]["count"]
    rows = [
        ("Office traffic", f"{metrics['http_reqs{scenario:office}']['count']} requests, up to 30 per second"),
        ("Failed", metrics["office_errors"]["passes"]),
        ("Latency p50 / p95", f"{normal['med']:.0f} ms / {normal['p(95)']:.0f} ms, measured from the GitHub runner"),
        ("Flood", f"{flood} requests in 20 seconds"),
        ("Refused with 429", metrics["refused"]["count"]),
        ("Server errors during the flood", metrics["flood_errors"]["passes"]),
    ]
    report("Load test", rows)
    return code


def set_variable(function, name, value):
    """Change one environment variable of a function. Returns the old value."""
    client = boto3.client("lambda")
    variables = client.get_function_configuration(FunctionName=function)["Environment"]["Variables"]
    client.update_function_configuration(FunctionName=function, Environment={"Variables": {**variables, name: value}})
    client.get_waiter("function_updated_v2").wait(FunctionName=function, WaiterConfig={"Delay": 2})
    return variables[name]


def depth(queue):
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
    return sum(
        int(n)
        for n in boto3.client("sqs").get_queue_attributes(QueueUrl=queue, AttributeNames=names)["Attributes"].values()
    )


def arn(queue):
    return boto3.client("sqs").get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]


def outage(desk):
    """Notifications are down. Tickets must keep working, somebody must be told, and nothing may be lost."""
    person, dead = desk.user("drill"), desk.test["dead_letter"]
    topic = set_variable(desk.test["notify"], "TOPIC_ARN", "arn:aws:sns:eu-central-1:000000000000:gone")
    try:
        start = time.monotonic()
        tickets = [person.ticket(f"Opened during the outage {n}")["id"] for n in range(1, 6)]
        opened = time.monotonic() - start
        parked = wait_for("all 5 in the dead letter queue", lambda: depth(dead) >= 5, 600, 5)
        alarm = {"AlarmNames": [f"{desk.test['table']}-dead-letters"]}
        cloudwatch = boto3.client("cloudwatch")
        alarmed = wait_for(
            "the alarm", lambda: cloudwatch.describe_alarms(**alarm)["MetricAlarms"][0]["StateValue"] == "ALARM", 600, 5
        )
        assert not any(desk.notified(t) for t in tickets)
    finally:
        set_variable(desk.test["notify"], "TOPIC_ARN", topic)
    boto3.client("sqs").start_message_move_task(SourceArn=arn(dead), DestinationArn=arn(desk.test["queue"]))
    recovered = wait_for("all 5 notifications", lambda: all(desk.notified(t) for t in tickets), 300, 2)
    report(
        "Drill: notifications are down",
        [
            ("Tickets opened during the outage", f"5 of 5, in {opened:.1f}s"),
            ("Failed messages parked after their retries", f"5 of 5, in {parked:.0f}s"),
            ("Alarm raised", f"{alarmed:.0f}s after that"),
            ("Delivered after the fix and one redrive", f"5 of 5, in {recovered:.0f}s"),
            ("Lost", "0"),
        ],
    )
    return 0


def bad_release(desk):
    """Release a version with a typo in its table name. CodeDeploy has to notice and take it back by itself."""
    target, person, client = desk.out["release"], desk.user("traffic"), boto3.client("lambda")
    good, _ = release.live(target)
    table = set_variable(target["function"], "TABLE_NAME", f"{desk.test['table']}-typo")
    try:
        bad = client.publish_version(FunctionName=target["function"], Description="Game day: broken on purpose")[
            "Version"
        ]
    finally:
        set_variable(target["function"], "TABLE_NAME", table)

    answers, stop, log, start = Counter(), threading.Event(), [], time.monotonic()

    def traffic():
        while not stop.wait(0.2):
            answers["failed" if person.call("GET", "/tickets")[0] >= 500 else "ok"] += 1

    def note(state):
        log.append((f"{time.monotonic() - start:.0f}s", state))
        print(*log[-1], flush=True)

    worker = threading.Thread(target=traffic)
    worker.start()
    try:
        info = release.follow(release.start(target, good, bad), target, note)
        wait_for("the old version to have all the traffic", lambda: release.live(target) == (good, {}), 300, 2)
        note(f"Rolled back: version {good} live, 100% of the traffic")
    finally:
        stop.set()
        worker.join()
    after = Counter(person.call("GET", "/tickets")[0] for _ in range(20))
    client.delete_function(FunctionName=target["function"], Qualifier=bad)
    total = sum(answers.values())
    report("Drill: a broken release", log, ("After", "CodeDeploy"))
    report(
        "Damage",
        [
            ("Requests during the release", total),
            ("Failed", f"{answers['failed']} ({answers['failed'] / total:.1%}). Without the canary: all of them"),
            ("Why it stopped", info.get("errorInformation", {}).get("message", info["status"])),
            ("20 requests after the rollback", dict(after)),
        ],
    )
    return 0 if info["status"] != "Succeeded" and after == {200: 20} else 1


def restore(desk):
    """Somebody deletes tickets from the table. Get them back from the point-in-time backup."""
    dynamodb, person, source = boto3.client("dynamodb"), desk.user("restore"), desk.test["table"]
    copy = f"{source}-restored"
    tickets = [person.ticket(f"Must survive {n}")["id"] for n in range(1, 4)]
    wait_for("the notifications", lambda: all(desk.notified(t) for t in tickets))
    moment = datetime.now(UTC).replace(microsecond=0)

    def restorable():
        backups = dynamodb.describe_continuous_backups(TableName=source)["ContinuousBackupsDescription"]
        return backups["PointInTimeRecoveryDescription"]["LatestRestorableDateTime"] > moment

    waited = wait_for("the backup to reach that moment", restorable, 900, 10)
    lost = [item for ticket in tickets for item in desk.items(ticket)]
    for item in lost:
        desk.table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
    assert person.call("GET", f"/tickets/{tickets[0]}")[0] == 404

    start = time.monotonic()
    dynamodb.restore_table_to_point_in_time(
        SourceTableName=source, TargetTableName=copy, RestoreDateTime=moment, GlobalSecondaryIndexOverride=[]
    )
    try:
        dynamodb.get_waiter("table_exists").wait(TableName=copy, WaiterConfig={"Delay": 10, "MaxAttempts": 240})
        ready = time.monotonic() - start
        backup = boto3.resource("dynamodb").Table(copy)
        for item in lost:  # only the keys are used, the content comes from the backup
            found = backup.get_item(Key={"PK": item["PK"], "SK": item["SK"]})["Item"]
            desk.table.put_item(Item=found, ConditionExpression="attribute_not_exists(PK)")
        back = [person.call("GET", f"/tickets/{t}")[0] for t in tickets]
        total = time.monotonic() - start
        same = [item for ticket in tickets for item in desk.items(ticket)] == lost
    finally:
        dynamodb.delete_table(TableName=copy)
    report(
        "Drill: deleted tickets",
        [
            ("How far the backup is behind the table (RPO)", f"{waited:.0f}s"),
            ("Restoring the table to a copy", f"{ready:.0f}s"),
            ("Tickets readable again (RTO)", f"{total:.0f}s"),
            ("Tickets back", f"{back.count(200)} of 3, {len(lost)} items, identical: {same}"),
        ],
    )
    return 0 if back == [200] * 3 and same else 1


if __name__ == "__main__":
    drills = {"load": load, "outage": outage, "bad-release": bad_release, "restore": restore}
    with Desk() as service_desk:
        code = drills[sys.argv[1]](service_desk)
    sys.exit(code)
