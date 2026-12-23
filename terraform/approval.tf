resource "aws_cloudwatch_log_group" "approval" {
  name              = "/aws/vendedlogs/${local.name}-approval"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "approval" {
  name     = "${local.name}-approval"
  role_arn = aws_iam_role.service["workflow"].arn
  definition = templatefile("${path.module}/approval.asl.json", {
    ask_arn    = "${local.function_arn_prefix}-approval-ask"
    record_arn = "${local.function_arn_prefix}-approval-record"
    timeout    = var.approval_timeout_seconds
  })

  logging_configuration {
    level                  = "ALL"
    include_execution_data = false # the execution data holds the task token
    log_destination        = "${aws_cloudwatch_log_group.approval.arn}:*"
  }

  tracing_configuration {
    enabled = true
  }

  depends_on = [aws_iam_role_policy.service]
}
