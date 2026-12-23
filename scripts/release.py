"""Shift traffic to the newest version of the API with a CodeDeploy canary, and wait for the outcome.

python scripts/release.py
"""

import json
import sys
import time

import boto3
from desk import Desk, report

DONE = {"Succeeded", "Failed", "Stopped"}


def start(target, current, version):
    """Ask CodeDeploy to move the alias from one version to another. Returns the deployment id."""
    content = {
        "version": 0.0,
        "Resources": [
            {
                "api": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {
                        "Name": target["function"],
                        "Alias": target["alias"],
                        "CurrentVersion": current,
                        "TargetVersion": version,
                    },
                }
            }
        ],
    }
    return boto3.client("codedeploy").create_deployment(
        applicationName=target["app"],
        deploymentGroupName=target["group"],
        revision={"revisionType": "AppSpecContent", "appSpecContent": {"content": json.dumps(content)}},
    )["deploymentId"]


def live(target):
    """(version that gets the main share of the traffic, {canary version: share})"""
    alias = boto3.client("lambda").get_alias(FunctionName=target["function"], Name=target["alias"])
    return alias["FunctionVersion"], alias.get("RoutingConfig", {}).get("AdditionalVersionWeights", {})


def follow(deployment_id, target, on_change=print):
    codedeploy, last = boto3.client("codedeploy"), None
    while True:
        info = codedeploy.get_deployment(deploymentId=deployment_id)["deploymentInfo"]
        version, canary = live(target)
        state = f"{info['status']}: version {version} live" + "".join(f", {w:.0%} on {v}" for v, w in canary.items())
        if state != last:
            on_change(state)
            last = state
        if info["status"] in DONE:
            return info
        time.sleep(5)


def main():
    target = Desk().out["release"]
    current, _ = live(target)
    if current == target["version"]:
        report("Release", [("API", f"version {current} is already live, nothing to shift")])
        return 0
    started = time.monotonic()
    info = follow(start(target, current, target["version"]), target, lambda s: print(s, flush=True))
    seconds = f"{time.monotonic() - started:.0f}s"
    rows = [("From", current), ("To", target["version"]), ("Result", info["status"]), ("Took", seconds)]
    if info["status"] != "Succeeded":
        rows.append(("Why", info.get("errorInformation", {}).get("message", "see CodeDeploy")))
    report("Release", rows)
    return 0 if info["status"] == "Succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
