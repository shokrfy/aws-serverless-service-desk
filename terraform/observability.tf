resource "aws_sns_topic" "alarms" {
  name = "${local.name}-alarms"
}

resource "aws_sns_topic_subscription" "email" {
  for_each  = nonsensitive(var.alert_email == "") ? {} : { alarms = aws_sns_topic.alarms.arn, tickets = aws_sns_topic.notifications.arn }
  topic_arn = each.value
  protocol  = "email"
  endpoint  = var.alert_email
}

locals {
  error_budget = 1 - var.slo_availability / 100

  # Multi-window burn rates from the Google SRE workbook. "burn 14.4" spends 2% of a 30-day budget in one hour.
  # The long window proves the problem is real, the short one proves it is still happening.
  burn_windows = {
    fast-long  = { rate = 14.4, period = 3600 }
    fast-short = { rate = 14.4, period = 300 }
    slow-long  = { rate = 6, period = 21600 }
    slow-short = { rate = 6, period = 1800 }
  }

  simple_alarms = {
    dead-letters = {
      text = "Something failed all its retries and needs a person. Runbook: docs/runbook.md#dead-letters"
      ns   = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", stat = "Maximum", limit = 1
      dims = { QueueName = aws_sqs_queue.dead_letters.name }
    }
    approvals-failed = {
      text = "An approval workflow failed. Runbook: docs/runbook.md#approvals"
      ns   = "AWS/States", metric = "ExecutionsFailed", stat = "Sum", limit = 1
      dims = { StateMachineArn = aws_sfn_state_machine.approval.arn }
    }
    latency = {
      text = "95% of API requests should finish within one second. Runbook: docs/runbook.md#latency"
      ns   = "AWS/ApiGateway", metric = "Latency", stat = "p95", limit = 1000
      dims = { ApiId = aws_apigatewayv2_api.desk.id }
    }
    throttled = {
      text = "Lambda has no free capacity left. Runbook: docs/runbook.md#throttling"
      ns   = "AWS/Lambda", metric = "Throttles", stat = "Sum", limit = 1
      dims = { FunctionName = module.function["api"].name }
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "simple" {
  for_each            = local.simple_alarms
  alarm_name          = "${local.name}-${each.key}"
  alarm_description   = each.value.text
  namespace           = each.value.ns
  metric_name         = each.value.metric
  dimensions          = each.value.dims
  statistic           = startswith(each.value.stat, "p") ? null : each.value.stat
  extended_statistic  = startswith(each.value.stat, "p") ? each.value.stat : null
  threshold           = each.value.limit
  period              = 60
  evaluation_periods  = each.key == "latency" ? 5 : 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "burn" {
  for_each            = local.burn_windows
  alarm_name          = "${local.name}-burn-${each.key}"
  alarm_description   = "Part of the SLO alarms, does not notify on its own."
  threshold           = each.value.rate * local.error_budget
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "ratio"
    expression  = "IF(total > 0, FILL(errors, 0) / total, 0)"
    label       = "Failed share"
    return_data = true
  }
  dynamic "metric_query" {
    for_each = { errors = "5xx", total = "Count" }
    content {
      id = metric_query.key
      metric {
        namespace   = "AWS/ApiGateway"
        metric_name = metric_query.value
        dimensions  = { ApiId = aws_apigatewayv2_api.desk.id }
        stat        = "Sum"
        period      = each.value.period
      }
    }
  }
}

resource "aws_cloudwatch_composite_alarm" "slo" {
  for_each          = { fast = "Page someone now", slow = "Open a ticket for today" }
  alarm_name        = "${local.name}-slo-${each.key}-burn"
  alarm_description = "${each.value}: the ${var.slo_availability}% availability target is being missed. Runbook: docs/runbook.md#slo"
  alarm_rule = join(" AND ", [
    for window in ["long", "short"] : "ALARM(\"${aws_cloudwatch_metric_alarm.burn["${each.key}-${window}"].alarm_name}\")"
  ])
  alarm_actions = [aws_sns_topic.alarms.arn]
  ok_actions    = [aws_sns_topic.alarms.arn]
}

locals {
  api_id = aws_apigatewayv2_api.desk.id
  widgets = [
    ["Requests and errors", "timeSeries", "Sum", [["AWS/ApiGateway", "Count", "ApiId", local.api_id], [".", "4xx", ".", "."], [".", "5xx", ".", ".", { color = "#d62728" }]]],
    ["API latency (ms)", "timeSeries", "p50", [["AWS/ApiGateway", "Latency", "ApiId", local.api_id], ["...", { stat = "p95" }], ["...", { stat = "p99" }]]],
    ["API function: concurrency and throttles", "timeSeries", "Maximum", [["AWS/Lambda", "ConcurrentExecutions", "FunctionName", module.function["api"].name], [".", "Throttles", ".", ".", { stat = "Sum", color = "#d62728" }]]],
    ["Tickets", "timeSeries", "Sum", [["ServiceDesk", "TicketsCreated"], [".", "SlaBreached", { color = "#d62728" }]]],
    ["Event pipeline", "timeSeries", "Sum", [["AWS/EventBridge/Pipes", "Invocations", "PipeName", "${local.name}-outbox"], [".", "ExecutionFailed", ".", ".", { color = "#d62728" }], ["AWS/SQS", "NumberOfMessagesDeleted", "QueueName", aws_sqs_queue.notifications.name, { label = "Notifications sent" }]]],
    ["Dead letters", "singleValue", "Maximum", [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.dead_letters.name]]],
  ]
}

resource "aws_cloudwatch_dashboard" "desk" {
  dashboard_name = local.name
  dashboard_body = jsonencode({
    widgets = concat([
      for i, w in local.widgets : {
        type       = "metric", width = 8, height = 6, x = (i % 3) * 8, y = floor(i / 3) * 6
        properties = { title = w[0], view = w[1], stat = w[2], metrics = w[3], region = var.region, period = 60 }
      }
      ], [{
        type = "alarm", width = 24, height = 3, x = 0, y = 12
        properties = {
          title  = "Alarms"
          alarms = concat([for a in aws_cloudwatch_composite_alarm.slo : a.arn], [for a in aws_cloudwatch_metric_alarm.simple : a.arn], [aws_cloudwatch_metric_alarm.canary.arn])
        }
    }])
  })
}
