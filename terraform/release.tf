# Releases. Terraform publishes a new version of the API function but does not send traffic to it:
# scripts/release.py asks CodeDeploy to shift the alias, and CodeDeploy shifts it back if an alarm fires.
resource "aws_lambda_alias" "live" {
  name             = "live"
  function_name    = module.function["api"].name
  function_version = module.function["api"].version

  lifecycle {
    ignore_changes = [function_version, routing_config]
  }
}

resource "aws_lambda_permission" "api" {
  statement_id  = "api-gateway"
  action        = "lambda:InvokeFunction"
  function_name = module.function["api"].name
  qualifier     = aws_lambda_alias.live.name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.desk.execution_arn}/*/*"
}

resource "aws_codedeploy_app" "api" {
  name             = local.name
  compute_platform = "Lambda"
}

resource "aws_codedeploy_deployment_config" "canary" {
  deployment_config_name = "${local.name}-canary"
  compute_platform       = "Lambda"
  traffic_routing_config {
    type = "TimeBasedCanary"
    time_based_canary {
      percentage = var.canary.percent
      interval   = var.canary.minutes
    }
  }
}

resource "aws_codedeploy_deployment_group" "api" {
  app_name               = aws_codedeploy_app.api.name
  deployment_group_name  = "${local.name}-api"
  deployment_config_name = aws_codedeploy_deployment_config.canary.id
  service_role_arn       = aws_iam_role.service["codedeploy"].arn

  deployment_style {
    deployment_option = "WITH_TRAFFIC_CONTROL"
    deployment_type   = "BLUE_GREEN"
  }

  alarm_configuration {
    enabled = true
    alarms  = [aws_cloudwatch_metric_alarm.canary.alarm_name]
  }

  auto_rollback_configuration {
    enabled = true
    events  = ["DEPLOYMENT_FAILURE", "DEPLOYMENT_STOP_ON_ALARM"]
  }
}

# Three failed requests in one minute are enough to stop a release. The SLO alarms are slower on purpose.
resource "aws_cloudwatch_metric_alarm" "canary" {
  alarm_name          = "${local.name}-canary-errors"
  alarm_description   = "The version being released is failing. CodeDeploy rolls back when this fires."
  namespace           = "AWS/ApiGateway"
  metric_name         = "5xx"
  dimensions          = { ApiId = aws_apigatewayv2_api.desk.id }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
