# Short timers, so an SLA breach and an expired approval can be watched instead of waited for.
environment              = "demo"
sla_minutes              = { P1 = 2, P2 = 30, P3 = 240, P4 = 1440 }
approval_timeout_seconds = 900
log_retention_days       = 3
disposable               = true
enable_test_client       = true
