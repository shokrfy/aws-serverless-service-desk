# DynamoDB stream -> Pipe -> bus -> rules. The stream is the outbox: a change and its event are one transaction.
resource "aws_cloudwatch_event_bus" "desk" {
  name = local.name
}

resource "aws_cloudwatch_event_archive" "desk" {
  name             = local.name
  event_source_arn = aws_cloudwatch_event_bus.desk.arn
  retention_days   = 7
}

resource "aws_pipes_pipe" "outbox" {
  name     = "${local.name}-outbox"
  role_arn = aws_iam_role.service["pipe"].arn
  source   = aws_dynamodb_table.desk.stream_arn
  target   = aws_cloudwatch_event_bus.desk.arn

  source_parameters {
    filter_criteria {
      filter {
        pattern = jsonencode({
          eventName = ["INSERT"]
          dynamodb  = { Keys = { SK = { S = [{ prefix = "EVENT#" }] } } }
        })
      }
    }
    dynamodb_stream_parameters {
      starting_position                  = "LATEST"
      batch_size                         = 10
      maximum_retry_attempts             = 10
      on_partial_batch_item_failure      = "AUTOMATIC_BISECT"
      maximum_record_age_in_seconds      = 3600
      maximum_batching_window_in_seconds = 0
      dead_letter_config {
        arn = aws_sqs_queue.dead_letters.arn
      }
    }
  }

  target_parameters {
    # Not jsonencode(): it would escape the < and > of the placeholders.
    input_template = "{${join(", ", [
      for field in ["eventId", "type", "ticketId", "actor", "at", "title", "requester", "kind", "priority", "dueAt"] :
      "\"${field}\": <$.dynamodb.NewImage.${field}.S>"
    ])}}"
    eventbridge_event_bus_parameters {
      source      = "service-desk"
      detail_type = "TicketEvent"
    }
  }

  depends_on = [aws_iam_role_policy.service]
}

resource "aws_sqs_queue" "dead_letters" {
  name                      = "${local.name}-dead-letters"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "notifications" {
  name                       = "${local.name}-notifications"
  visibility_timeout_seconds = 60 # six times the function timeout, as Lambda recommends
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead_letters.arn
    maxReceiveCount     = 3
  })
}

data "aws_iam_policy_document" "queue" {
  for_each = { notifications = aws_sqs_queue.notifications.arn, dead_letters = aws_sqs_queue.dead_letters.arn }
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [each.value]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:events:${var.region}:${local.account}:rule/*"]
    }
  }
}

resource "aws_sqs_queue_policy" "notifications" {
  queue_url = aws_sqs_queue.notifications.url
  policy    = data.aws_iam_policy_document.queue["notifications"].json
}

resource "aws_sqs_queue_policy" "dead_letters" {
  queue_url = aws_sqs_queue.dead_letters.url
  policy    = data.aws_iam_policy_document.queue["dead_letters"].json
}

resource "aws_lambda_event_source_mapping" "notifications" {
  event_source_arn        = aws_sqs_queue.notifications.arn
  function_name           = module.function["notify"].arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
  scaling_config {
    maximum_concurrency = 2 # a burst of tickets must not take Lambda capacity from the API
  }
}

resource "aws_sns_topic" "notifications" {
  name = "${local.name}-notifications"
}

resource "aws_scheduler_schedule_group" "sla" {
  name = "${local.name}-sla"
}

locals {
  rules = {
    notify = {
      bus     = aws_cloudwatch_event_bus.desk.name
      pattern = { source = ["service-desk"], detail = { type = ["created", "approved", "rejected", "expired", "resolved", "sla_breached"] } }
      target  = aws_sqs_queue.notifications.arn
      role    = null
    }
    sla = {
      bus     = aws_cloudwatch_event_bus.desk.name
      pattern = { source = ["service-desk"], detail = { type = ["created", "approved", "updated", "resolved"] } }
      target  = module.function["sla-plan"].arn
      role    = null
    }
    approval = {
      bus     = aws_cloudwatch_event_bus.desk.name
      pattern = { source = ["service-desk"], detail = { type = ["created"], kind = ["access"] } }
      target  = aws_sfn_state_machine.approval.arn
      role    = aws_iam_role.service["events"].arn
    }
    upload = {
      bus     = "default"
      pattern = { source = ["aws.s3"], detail-type = ["Object Created"], detail = { bucket = { name = [local.files_bucket] } } }
      target  = module.function["file-uploaded"].arn
      role    = null
    }
  }
}

resource "aws_cloudwatch_event_rule" "this" {
  for_each       = local.rules
  name           = "${local.name}-${each.key}"
  event_bus_name = each.value.bus
  event_pattern  = jsonencode(each.value.pattern)
}

resource "aws_cloudwatch_event_target" "this" {
  for_each       = local.rules
  rule           = aws_cloudwatch_event_rule.this[each.key].name
  event_bus_name = each.value.bus
  arn            = each.value.target
  role_arn       = each.value.role

  dead_letter_config {
    arn = aws_sqs_queue.dead_letters.arn
  }
  retry_policy {
    maximum_retry_attempts       = 10
    maximum_event_age_in_seconds = 3600
  }
}

resource "aws_lambda_permission" "events" {
  for_each      = { sla = "sla-plan", upload = "file-uploaded" }
  statement_id  = "eventbridge"
  action        = "lambda:InvokeFunction"
  function_name = module.function[each.value].name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.this[each.key].arn
}
