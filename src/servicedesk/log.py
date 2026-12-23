"""One JSON object per log line, plus custom metrics in the embedded metric format (no API call, no extra latency)."""

import json
import time


def info(message, **fields):
    print(json.dumps({"level": "INFO", "message": message, **fields}, default=str))


def error(message, **fields):
    print(json.dumps({"level": "ERROR", "message": message, **fields}, default=str))


def metric(name, value=1, unit="Count", **fields):
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {"Namespace": "ServiceDesk", "Dimensions": [[]], "Metrics": [{"Name": name, "Unit": unit}]}
                    ],
                },
                name: value,
                **fields,
            }
        )
    )
