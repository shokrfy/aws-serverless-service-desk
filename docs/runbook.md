# Runbook

Every alarm links to a section here. Start with the CloudWatch dashboard `service-desk-<environment>`.

## SLO

*Too many API requests fail with a 5xx. "fast" means today's problem gets a person now, "slow" can wait for working hours.*

1. Was there a release in the last hour? Check CodeDeploy. To go back, start a deployment to the previous version from the CodeDeploy console, or revert the commit.
2. Find the errors. Logs Insights on `/service-desk/service-desk-<environment>-api`:
   ```
   fields @timestamp, route, type, detail, requestId | filter level = "ERROR" | sort @timestamp desc
   ```
3. A user has a `requestId` in the error message. Search for it to get that one failure.

## Dead letters

*Something failed all its retries. Nothing is lost: it waits up to 14 days in the queue `service-desk-<environment>-dead-letters`.*

1. Look at a message in the SQS console, without deleting it. The queue has four sources:

   | The message has | It came from | After the fix |
   |---|---|---|
   | `detail-type` at the top level | the notification queue, or a rule that could not reach its target | send it back to `...-notifications`, or replay the bus archive |
   | `requestContext` and `requestPayload` | a function called by an event (`sla-plan`, `sla-due`, `file-uploaded`) | invoke the function again with `requestPayload` |
   | only `ticketId` and `dueAt` | the scheduler could not start `sla-due` | invoke `sla-due` with it |
   | `DDBStreamBatchInfo` | the pipe could not publish | replay is not possible from the message; read the events of those tickets from the table |

2. Fix the cause first. Then, for notifications, start a DLQ redrive with `...-notifications` as the destination. People do not get duplicates: `notify` remembers what it has sent for 3 days.

## Approvals

*An approval workflow failed.* Open the execution in Step Functions; the red step has the error. The ticket still says "Waiting for approval". After the fix, use **Redrive** on the execution. It continues from the failed step.

## Latency

*95% of requests should take less than a second.* Open the X-Ray trace map and see which part grew. Usual causes: cold starts after a quiet night (goes away by itself), or DynamoDB throttling, visible as retries in the trace.

## Throttling

*Lambda had no free capacity.* The quota is per account and region. Check whether another function is using it. New accounts start with a very low quota; ask for more in Service Quotas. Raising the API Gateway limit makes this worse.

## Restoring deleted data

1. Do not restore over the live table. Restore to a **copy**, at a time just before the mistake.
2. Copy only the missing items back, with `attribute_not_exists(PK)`, so newer data cannot be overwritten.
3. Putting an `EVENT#` item back publishes it again. Notifications ignore repeats for 3 days. For an access request older than that, stop the workflow it starts.
4. Delete the copy.

[`scripts/gameday.py restore`](../scripts/gameday.py) does exactly this, and measures it.
