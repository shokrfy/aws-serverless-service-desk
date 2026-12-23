# Serverless IT service desk on AWS

The internal system every IT department runs: people report what is broken, ask for access, attach a screenshot, and follow the ticket until it is solved. The IT team works from a queue sorted by urgency.

It is a small product built the way a production one is: everything in Terraform, no stored keys, releases that undo themselves, and drills that break it on purpose.

> **Status:** the code and the infrastructure are written, and their tests pass locally. The first deployment has not run yet, so this page makes no claim about live behaviour. Measured results will be added after it.

![Work queue with tickets sorted by priority, each with the time left on its SLA](docs/images/work-queue-local-demo.jpg)
<sub>The local demo (`python -m dev.server`) with sample tickets.</sub>

## What it does

- **Incidents** get a deadline from their priority. If the time runs out, the ticket is marked and the team is told.
- **Access requests** wait for a manager. Nobody can approve their own, and a request that nobody answers expires.
- **Attachments** go from the browser straight to S3, which enforces the type and the size.
- **Every change** is history on the ticket and an event other systems can use. Both are the same record, saved in the same transaction as the change.

## Architecture

![Request path and event path of the service desk](docs/images/architecture.svg)

The person waits only for the request path. Notifications, SLA timers and approvals happen afterwards, so a broken mail topic cannot stop anybody from opening a ticket.

## Decisions

| Question | Answer |
|---|---|
| Why no servers and no VPC? | [Idle most of the day, and nothing to put in a private network](docs/adr/0001-serverless-without-a-vpc.md) |
| What if saving works but the event is lost? | [It cannot be: they are one transaction](docs/adr/0002-one-table-and-a-transactional-outbox.md) |
| Where does a request wait for two days? | [In Step Functions, for free](docs/adr/0003-approvals-wait-in-step-functions.md) |
| How is a missed SLA noticed? | [One timer per ticket, not a job every minute](docs/adr/0004-one-timer-per-ticket.md) |
| What happens to a bad release? | [10% of the traffic for 5 minutes, then back by itself](docs/adr/0005-terraform-does-not-move-traffic.md) |
| Where are WAF, KMS keys and a second region? | [Left out, with the condition for adding each](docs/adr/0006-what-we-did-not-buy.md) |
| What can a stolen pipeline do? | [Not make itself an administrator](docs/adr/0007-the-pipeline-cannot-promote-itself.md) |

Also: the [threat model](docs/threat-model.md) and the [runbook](docs/runbook.md) that every alarm links to.

## From commit to production

```mermaid
flowchart LR
  C[Code<br/>unit tests] --> D
  I[Infrastructure<br/>Terraform tests, TFLint] --> D
  S[Security<br/>Trivy, cfn-lint] --> D
  D[Deploy<br/>terraform apply] --> R[Canary<br/>10% for 5 minutes]
  R -->|alarm| B[Automatic rollback]
  R -->|quiet| V[End-to-end test<br/>as four users]
```

A pull request gets a `terraform plan` from a read-only role instead. The [game day workflow](.github/workflows/gameday.yml) runs four drills against the deployed system:

| Drill | Question |
|---|---|
| `load` | Is it still fast at 30 requests per second, and is a flood refused without errors? |
| `outage` | Notifications are down. Do tickets still work, does the alarm fire, is anything lost? |
| `bad-release` | A version with a wrong table name goes out. How many requests fail before it is rolled back? |
| `restore` | Somebody deleted tickets. How long until they are back? |

## Try it

**On a laptop, without an AWS account.** The real Lambda code runs against an in-memory AWS, and a menu switches between an employee, an agent and a manager.

```bash
pip install -r requirements-dev.txt
PYTHONPATH=src python -m dev.server   # http://localhost:8080
pytest                                # unit tests
```

**In your own AWS account.**

1. Deploy [`bootstrap/bootstrap.yaml`](bootstrap/bootstrap.yaml) once with CloudFormation. `GitHubSubjectPrefix` is the `sub_claim_prefix` from `GET /repos/{owner}/{repo}/actions/oidc/customization/sub`.
2. In GitHub, create the environment `demo` for the `main` branch only. Save the two role ARNs from the stack outputs as the secrets `AWS_DEPLOY_ROLE` and `AWS_PLAN_ROLE`, and set the variable `AWS_ENABLED` to `true`.
3. Run the `pipeline` workflow. When you are done, run `destroy`, then delete the bootstrap stack and its state bucket.

`terraform/envs/demo.tfvars` uses short timers and disposable data. Without it the defaults are the production ones: deletion protection on, 35 days of recovery, real SLA times.

## Where the AWS certifications show up

| Exam domain | In this project |
|---|---|
| **Cloud Practitioner** · Cloud concepts | Pay per use instead of idle servers, managed services over patching |
| Security and compliance | IAM roles only, MFA support, encryption, shared responsibility in the [threat model](docs/threat-model.md) |
| Technology and services | Compute, storage, database, integration, identity and monitoring, each with a reason |
| Billing and support | Throttling and capacity ceilings as cost guards, cost tags, everything disposable |
| **Solutions Architect Associate** · Secure | Least privilege per function, permissions boundary, OIDC, private buckets behind CloudFront |
| Resilient | Queues, retries, dead letters, idempotent consumers, point-in-time recovery |
| High-performing | Single-query access patterns, caching at the edge, uploads that skip the API |
| Cost-optimized | On-demand everything, ARM functions, S3 lifecycle, [what was not bought](docs/adr/0006-what-we-did-not-buy.md) |

## Layout

```
src/servicedesk/   domain rules, table access, API, event workers
web/               the site: plain HTML, CSS and JavaScript, no build step
terraform/         one module for functions, one file per concern, tests
bootstrap/         the only part deployed by hand
scripts/           release, end-to-end test, game day
dev/               the local demo
```

[MIT](LICENSE)
