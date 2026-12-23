# 2. One table, and an event is part of the write

**Problem.** Saving a ticket and then publishing an event are two calls. If the second one fails, the ticket exists and nobody hears about it. Publishing first is worse: people hear about a ticket that does not exist.

**Decision.** The ticket and its event are written in one DynamoDB transaction. An EventBridge Pipe reads the table stream, keeps only new `EVENT#` items, and puts them on the bus. The history shown on the ticket page and the events other systems receive are the same records.

**Consequences.**
- An event exists if, and only if, the change was saved.
- Delivery is "at least once", so every consumer must accept duplicates. `notify` stores a marker per event id with a 3-day TTL.
- Two agents editing the same ticket: the write is conditional on `version`, so the second one gets a 409 and reloads.
- A transaction costs twice the write units of plain writes. At this size that is cheaper than one lost ticket.

**Single table.** The access patterns are known and few: a ticket with its history, my tickets, the work queue by urgency. Each is one query. The key design is at the top of [`store.py`](../../src/servicedesk/store.py).
