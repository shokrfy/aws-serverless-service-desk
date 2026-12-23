# 1. Serverless, and no VPC

**Decision.** Lambda, API Gateway, DynamoDB and managed event services. No servers, no containers, no VPC.

**Why.** A service desk is idle most of the day and all night. With pay-per-use services an idle hour costs close to nothing, and nobody patches an operating system.
Nothing here needs a private network: every call goes to an AWS API, over TLS, with an IAM role that names the exact resource. A VPC would add NAT gateways or interface endpoints, which cost money every hour, and would not replace any of those checks.

**Price we pay.** Cold starts on the first request after a quiet period. A hard concurrency quota per account. Local testing needs a fake AWS ([`dev/server.py`](../../dev/server.py)).

**When this is wrong.** Steady high traffic, or a company database that is only reachable inside a network. Then containers on Fargate inside a VPC win.
