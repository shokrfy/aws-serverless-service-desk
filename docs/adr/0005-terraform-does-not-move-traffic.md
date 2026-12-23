# 5. Terraform builds the new version, CodeDeploy gives it traffic

**Decision.** `terraform apply` publishes a new version of the API function but ignores the alias that receives traffic. [`scripts/release.py`](../../scripts/release.py) then asks CodeDeploy to send it 10% of the requests for 5 minutes. If the error alarm fires, CodeDeploy moves everything back without a person.

**Why.** Tests cannot catch a wrong table name in production configuration. A canary can, and it limits the damage to a tenth of the requests for a few minutes.

**Details that matter.**
- The code turns every exception into a clean 500, so Lambda's own `Errors` metric stays at zero. The alarm watches the 5xx count of API Gateway instead, which is also what users feel.
- Only the API is released this way. The event functions have retries and a dead letter queue, which already make a bad version recoverable.

**Limit.** With almost no traffic a canary proves nothing: fewer than 3 failures in a minute do not fire the alarm. That is why the end-to-end test runs after every release.
