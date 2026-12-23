# 6. What was left out, and when to add it

Every item here is a normal recommendation. Each was left out for a reason, and has a condition that would change the answer.

| Left out | Why | Add it when |
|---|---|---|
| AWS WAF | Fixed monthly price per ACL and rule. The API accepts nothing without a valid token, and API Gateway throttles | The site gets a public form, or the logs show attacks |
| Customer managed KMS keys | Everything is already encrypted with AWS managed keys. Own keys add a monthly price per key and a new way to lose data | An auditor asks for key control or separate key administrators |
| Custom domain | The demo does not own one | Before real users: it also allows TLS 1.2 as the minimum, which the default CloudFront certificate does not |
| CloudFront and S3 access logs | API Gateway already logs every API call with the user name. The site is five public files | Somebody has to investigate traffic to the static site |
| Second region | A restore or redeploy is good enough for an internal tool. Two regions double the moving parts | An hour of downtime costs more than running the copy |
| Provisioned concurrency | Paid every hour to hide a cold start of under a second or two | The latency alarm says so |
