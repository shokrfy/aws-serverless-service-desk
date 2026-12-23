data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/build/code.zip"
  excludes    = ["**/__pycache__/**"]
}

locals {
  table_arn = aws_dynamodb_table.desk.arn

  # Every function gets the same package but its own role. `allow` is the whole list of what it may do.
  functions = {
    api = {
      handler = "servicedesk.api.handler"
      memory  = 512
      async   = false
      env     = { FILES_BUCKET = local.files_bucket }
      allow = [
        { actions = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"], on = [local.table_arn, "${local.table_arn}/index/*"] },
        { actions = ["s3:GetObject", "s3:PutObject"], on = ["${aws_s3_bucket.files.arn}/*"] },
        { actions = ["states:SendTaskSuccess"], on = ["*"] }, # this action has no resource-level permissions
      ]
    }
    notify = {
      handler = "servicedesk.workers.notify"
      memory  = 256
      async   = false
      env     = { TOPIC_ARN = aws_sns_topic.notifications.arn }
      allow = [
        { actions = ["dynamodb:PutItem", "dynamodb:DeleteItem"], on = [local.table_arn] },
        { actions = ["sns:Publish"], on = [aws_sns_topic.notifications.arn] },
        { actions = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], on = [aws_sqs_queue.notifications.arn] },
      ]
    }
    sla-plan = {
      handler = "servicedesk.workers.plan_sla"
      memory  = 256
      async   = true
      env = {
        SCHEDULE_GROUP     = aws_scheduler_schedule_group.sla.name
        SCHEDULER_ROLE_ARN = aws_iam_role.service["scheduler"].arn
        SLA_DUE_ARN        = "arn:${local.partition}:lambda:${var.region}:${local.account}:function:${local.name}-sla-due"
        DLQ_ARN            = aws_sqs_queue.dead_letters.arn
      }
      allow = [
        { actions = ["dynamodb:GetItem"], on = [local.table_arn] },
        { actions = ["scheduler:CreateSchedule", "scheduler:DeleteSchedule"], on = ["arn:${local.partition}:scheduler:${var.region}:${local.account}:schedule/${aws_scheduler_schedule_group.sla.name}/*"] },
        { actions = ["iam:PassRole"], on = [aws_iam_role.service["scheduler"].arn] },
      ]
    }
    sla-due = {
      handler = "servicedesk.workers.sla_due"
      memory  = 256
      async   = true
      env     = {}
      allow   = [{ actions = ["dynamodb:GetItem", "dynamodb:PutItem"], on = [local.table_arn] }]
    }
    approval-ask = {
      handler = "servicedesk.workers.ask_approval"
      memory  = 256
      async   = false
      env     = {}
      allow   = [{ actions = ["dynamodb:PutItem"], on = [local.table_arn] }]
    }
    approval-record = {
      handler = "servicedesk.workers.record_decision"
      memory  = 256
      async   = false
      env     = {}
      allow   = [{ actions = ["dynamodb:GetItem", "dynamodb:PutItem"], on = [local.table_arn] }]
    }
    file-uploaded = {
      handler = "servicedesk.workers.file_uploaded"
      memory  = 256
      async   = true
      env     = {}
      allow   = [{ actions = ["dynamodb:UpdateItem"], on = [local.table_arn] }]
    }
  }
}

data "aws_iam_policy_document" "function" {
  for_each = local.functions
  dynamic "statement" {
    for_each = each.value.allow
    content {
      actions   = statement.value.actions
      resources = statement.value.on
    }
  }
}

module "function" {
  source   = "./modules/function"
  for_each = local.functions

  name                 = "${local.name}-${each.key}"
  handler              = each.value.handler
  memory               = each.value.memory
  package              = { path = data.archive_file.code.output_path, hash = data.archive_file.code.output_base64sha256 }
  policy_json          = data.aws_iam_policy_document.function[each.key].json
  permissions_boundary = local.boundary_arn
  event_driven         = each.value.async
  dead_letter_arn      = aws_sqs_queue.dead_letters.arn
  log_group_prefix     = "/service-desk"
  log_retention_days   = var.log_retention_days

  environment = merge(each.value.env, {
    TABLE_NAME  = aws_dynamodb_table.desk.name
    SLA_MINUTES = join(",", [for p in ["P1", "P2", "P3", "P4"] : "${p}=${var.sla_minutes[p]}"])
  })
}
