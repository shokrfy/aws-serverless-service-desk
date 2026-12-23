# One Lambda function with its own role, its own log group and nothing it does not need.
# This is the only module in the project: it is the only thing that repeats.
terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "name" {
  description = "Function name."
  type        = string
}

variable "handler" {
  description = "Python handler, for example servicedesk.api.handler."
  type        = string
}

variable "package" {
  description = "Zip file with the code."
  type        = object({ path = string, hash = string })
}

variable "policy_json" {
  description = "What this function may do, besides writing its own logs and traces."
  type        = string
}

variable "environment" {
  description = "Environment variables."
  type        = map(string)
  default     = {}
}

variable "permissions_boundary" {
  description = "ARN of the policy that caps the role."
  type        = string
}

variable "event_driven" {
  description = "True for functions that are invoked asynchronously. Their failed events go to dead_letter_arn."
  type        = bool
  default     = false
}

variable "dead_letter_arn" {
  description = "SQS queue for events that still fail after Lambda's own retries."
  type        = string
  default     = null
}

variable "log_group_prefix" {
  description = "Prefix of the log group name."
  type        = string
}

variable "log_retention_days" {
  description = "Log retention."
  type        = number
}

variable "timeout" {
  description = "Timeout in seconds."
  type        = number
  default     = 10
}

variable "memory" {
  description = "Memory in MB. CPU grows with it."
  type        = number
  default     = 256
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "this" {
  source_policy_documents = [var.policy_json]

  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this.arn}:*"]
  }

  statement {
    sid       = "Traces"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }

  dynamic "statement" {
    for_each = var.event_driven ? [var.dead_letter_arn] : []
    content {
      sid       = "DeadLetters"
      actions   = ["sqs:SendMessage"]
      resources = [statement.value]
    }
  }
}

resource "aws_iam_role" "this" {
  name                 = var.name
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = var.permissions_boundary
}

resource "aws_iam_role_policy" "this" {
  name   = "least-privilege"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.this.json
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "${var.log_group_prefix}/${var.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "this" {
  function_name    = var.name
  role             = aws_iam_role.this.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = var.handler
  filename         = var.package.path
  source_code_hash = var.package.hash
  timeout          = var.timeout
  memory_size      = var.memory
  publish          = true

  environment {
    variables = var.environment
  }

  logging_config {
    log_format = "Text" # the code already writes one JSON object per line
    log_group  = aws_cloudwatch_log_group.this.name
  }

  tracing_config {
    mode = "Active"
  }

  depends_on = [aws_iam_role_policy.this]
}

resource "aws_lambda_function_event_invoke_config" "this" {
  count                        = var.event_driven ? 1 : 0
  function_name                = aws_lambda_function.this.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = var.dead_letter_arn
    }
  }
}

output "arn" {
  description = "Unqualified ARN."
  value       = aws_lambda_function.this.arn
}

output "name" {
  description = "Function name."
  value       = aws_lambda_function.this.function_name
}

output "version" {
  description = "Version published by the last apply."
  value       = aws_lambda_function.this.version
}
