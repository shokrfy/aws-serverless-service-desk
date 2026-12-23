# 3. Approvals wait in Step Functions

**Decision.** An access request starts a Step Functions execution that stops at a task token. The API sends the token back when a manager decides. If nobody answers in time, the workflow itself marks the request as expired.

**Why.** Waiting two days is the main thing this process does. A Standard workflow bills per state transition, so waiting is free, survives every deployment, and the timeout is one line instead of a cleanup job.

**Safety.** The token allows its holder to finish the approval, so it is treated like a password: stored in an item the API never returns, and left out of the execution logs (`include_execution_data = false`). A manager cannot approve their own request; the check is in [`domain.py`](../../src/servicedesk/domain.py), not in the browser.

**Alternative.** A status field and a scheduled job that looks for old requests. Fewer services, but the timeout, retry and audit trail would be our code.
