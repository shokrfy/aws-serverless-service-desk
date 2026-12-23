# Roles used by AWS services. The roles of the functions are in modules/function.
locals {
  function_arn_prefix = "arn:${local.partition}:lambda:${var.region}:${local.account}:function:${local.name}"

  service_roles = {
    pipe = {
      principal = "pipes.amazonaws.com"
      allow = [
        { actions = ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:ListStreams"], on = ["${aws_dynamodb_table.desk.arn}/stream/*"] },
        { actions = ["events:PutEvents"], on = [aws_cloudwatch_event_bus.desk.arn] },
        { actions = ["sqs:SendMessage"], on = [aws_sqs_queue.dead_letters.arn] },
      ]
    }
    events = {
      principal = "events.amazonaws.com"
      allow     = [{ actions = ["states:StartExecution"], on = ["arn:${local.partition}:states:${var.region}:${local.account}:stateMachine:${local.name}-approval"] }]
    }
    scheduler = {
      principal = "scheduler.amazonaws.com"
      allow = [
        { actions = ["lambda:InvokeFunction"], on = ["${local.function_arn_prefix}-sla-due"] },
        { actions = ["sqs:SendMessage"], on = [aws_sqs_queue.dead_letters.arn] },
      ]
    }
    workflow = {
      principal = "states.amazonaws.com"
      allow = [
        { actions = ["lambda:InvokeFunction"], on = ["${local.function_arn_prefix}-approval-ask", "${local.function_arn_prefix}-approval-record"] },
        # Log delivery and X-Ray have no resource-level permissions. This is the policy AWS documents.
        { actions = ["logs:CreateLogDelivery", "logs:GetLogDelivery", "logs:UpdateLogDelivery", "logs:DeleteLogDelivery", "logs:ListLogDeliveries", "logs:PutResourcePolicy", "logs:DescribeResourcePolicies", "logs:DescribeLogGroups"], on = ["*"] },
        { actions = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], on = ["*"] },
      ]
    }
    codedeploy = {
      principal = "codedeploy.amazonaws.com"
      allow = [
        { actions = ["lambda:GetAlias", "lambda:UpdateAlias", "lambda:GetProvisionedConcurrencyConfig"], on = ["${local.function_arn_prefix}-api", "${local.function_arn_prefix}-api:*"] },
        { actions = ["cloudwatch:DescribeAlarms"], on = ["*"] },
      ]
    }
  }
}

data "aws_iam_policy_document" "service_trust" {
  for_each = local.service_roles
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = [each.value.principal]
    }
    # Confused deputy: the service may use the role only on behalf of this account.
    dynamic "condition" {
      for_each = each.key == "codedeploy" ? [] : [1]
      content {
        test     = "StringEquals"
        variable = "aws:SourceAccount"
        values   = [local.account]
      }
    }
  }
}

data "aws_iam_policy_document" "service" {
  for_each = local.service_roles
  dynamic "statement" {
    for_each = each.value.allow
    content {
      actions   = statement.value.actions
      resources = statement.value.on
    }
  }
}

resource "aws_iam_role" "service" {
  for_each             = local.service_roles
  name                 = "${local.name}-${each.key}"
  assume_role_policy   = data.aws_iam_policy_document.service_trust[each.key].json
  permissions_boundary = local.boundary_arn
}

resource "aws_iam_role_policy" "service" {
  for_each = local.service_roles
  name     = "least-privilege"
  role     = aws_iam_role.service[each.key].id
  policy   = data.aws_iam_policy_document.service[each.key].json
}
