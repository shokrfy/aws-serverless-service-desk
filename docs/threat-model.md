# Threat model

What is worth attacking: ticket content (people paste passwords and customer names into tickets), attachments, and the approval step, because an approved request gives somebody access to something.

| Threat | What stops it | Where | Checked by |
|---|---|---|---|
| Calling the API without signing in | JWT authorizer on every route | `terraform/api.tf` | Terraform test, end-to-end test |
| Reading somebody else's ticket by guessing its number | Ownership check on every route, answers 404 so numbers leak nothing | `api.py: _visible` | unit and end-to-end tests |
| Approving your own request | Rule in the domain code, not in the browser | `domain.py: check_decision` | unit tests |
| Stealing the approval token | Never returned by the API, never logged | `store.py`, `approval.tf` | unit tests |
| Script in a ticket title or comment | The page is built without `innerHTML`; the CSP allows no inline script | `web/app.js`, `site.tf` | Terraform test, end-to-end test |
| Uploading a program, a huge file or an HTML page | Type and size are signed into the upload form and enforced by S3; downloads are always sent as attachments | `api.py: new_file` | end-to-end test |
| Stealing the sign-in code | Authorization code with PKCE and a `state` check, no secret in the browser | `web/auth.js` | review |
| A flood of requests to run up the bill | API Gateway throttling, a table throughput ceiling, a Lambda concurrency quota | `api.tf`, `data.tf` | load test |
| Stolen pipeline credentials | They last an hour, work from one environment, and cannot create an unlimited role | `bootstrap/bootstrap.yaml` | review |
| A poisoned GitHub Action | Actions are pinned to a commit, not to a tag | `.github/workflows` | review |
| Deleting data by mistake | Point-in-time recovery, versioned bucket, deletion protection outside the demo | `data.tf` | Terraform test, restore drill |

**Accepted risks**
- The access token is in `sessionStorage`. A script running on the page could read it; the CSP is the defence. It expires after an hour.
- `states:SendTaskSuccess` has no resource-level permissions, so the API role allows it on `*`. The secret is the token itself.
- MFA is optional. For real use, set `mfa_configuration = "ON"` or connect the company's identity provider to Cognito.
- Attachments are not scanned for malware. Amazon GuardDuty Malware Protection for S3 would be the next step.
