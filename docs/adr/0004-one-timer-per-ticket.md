# 4. One timer per ticket

**Decision.** Each open ticket has one EventBridge Scheduler entry, set to the moment its SLA runs out. Changing the priority replaces it, resolving the ticket removes it, and it deletes itself after it fires.

**Why not a job every minute?** That job runs about 43,000 times a month, mostly to find nothing, reads every open ticket each time, and is up to a minute late. A timer costs one call per ticket and fires on time.

**Race.** A ticket can be resolved in the same second its timer fires. The handler therefore reads the ticket again and only marks a breach if the ticket is still active and still has the same deadline.
