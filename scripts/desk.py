"""Shared by the scripts that talk to a deployed service desk. Input: the file written by `terraform output -json`."""

import json
import os
import secrets
import time
import urllib.error
import urllib.request
from functools import cached_property
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key


class User:
    def __init__(self, desk, name, token):
        self.desk, self.name, self.token = desk, name, token

    def call(self, method, path, body=None):
        return http(
            method,
            f"{self.desk.url}/api{path}",
            json.dumps(body).encode() if body is not None else None,
            {"authorization": f"Bearer {self.token}", "content-type": "application/json"},
        )

    def ticket(self, title="Drill", **fields):
        status, ticket = self.call("POST", "/tickets", {"title": title, "description": "Created by a test", **fields})
        assert status == 201, f"could not create a ticket: {status} {ticket}"
        return ticket


class Desk:
    """Creates throwaway users with random passwords, and deletes them on the way out."""

    def __init__(self):
        outputs = json.loads(Path(os.environ["DESK_OUTPUTS"]).read_text())
        self.out = {name: output["value"] for name, output in outputs.items()}
        self.url, self.test = self.out["site_url"], self.out["test"]
        self.cognito = boto3.client("cognito-idp")
        self._users = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for name in self._users:
            self.cognito.admin_delete_user(UserPoolId=self.test["user_pool"], Username=name)

    @cached_property
    def table(self):
        return boto3.resource("dynamodb").Table(self.test["table"])

    def user(self, name, *groups):
        name = f"{name}-{secrets.token_hex(3)}"
        password = f"{secrets.token_urlsafe(24)}aA1!"
        pool = {"UserPoolId": self.test["user_pool"], "Username": name}
        self.cognito.admin_create_user(**pool, MessageAction="SUPPRESS")
        self._users.append(name)
        self.cognito.admin_set_user_password(**pool, Password=password, Permanent=True)
        for group in groups:
            self.cognito.admin_add_user_to_group(**pool, GroupName=group)
        answer = self.cognito.admin_initiate_auth(
            UserPoolId=self.test["user_pool"],
            ClientId=self.test["client"],
            AuthFlow="ADMIN_USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": name, "PASSWORD": password},
        )
        return User(self, name, answer["AuthenticationResult"]["AccessToken"])

    def items(self, ticket_id, prefix=""):
        key = Key("PK").eq(f"TICKET#{ticket_id}")
        return self.table.query(KeyConditionExpression=key & Key("SK").begins_with(prefix) if prefix else key)["Items"]

    def notified(self, ticket_id):
        """True when the first event of the ticket has gone through stream, pipe, bus, queue and SNS."""
        event = self.items(ticket_id, "EVENT#")[0]["eventId"]
        return "Item" in self.table.get_item(Key={"PK": f"SEEN#{event}", "SK": "SEEN"})


def http(method, url, body=None, headers=None):
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def wait_for(what, condition, timeout=60, every=1.0):
    """Poll until condition() is truthy. Returns the seconds it took."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if condition():
            return time.monotonic() - start
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout}s waiting for: {what}")


def report(title, rows, header=("Step", "Result")):
    """Print a Markdown table, and add it to the GitHub Actions run summary."""
    lines = [f"### {title}", "", f"| {' | '.join(header)} |", f"|{'---|' * len(header)}"]
    lines += [f"| {' | '.join(str(cell) for cell in row)} |" for row in rows]
    text = "\n".join(lines) + "\n"
    print(f"\n{text}", flush=True)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            summary.write(text + "\n")
