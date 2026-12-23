locals {
  # Kept identical to ROUTES in src/servicedesk/api.py by tests/test_contract.py.
  routes = toset([
    "GET /api/me",
    "GET /api/stats",
    "GET /api/tickets",
    "POST /api/tickets",
    "GET /api/tickets/{id}",
    "PATCH /api/tickets/{id}",
    "POST /api/tickets/{id}/comments",
    "POST /api/tickets/{id}/decision",
    "POST /api/tickets/{id}/files",
    "GET /api/tickets/{id}/files/{fileId}",
  ])
}

resource "aws_apigatewayv2_api" "desk" {
  name          = local.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_authorizer" "jwt" {
  api_id           = aws_apigatewayv2_api.desk.id
  name             = "cognito"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  jwt_configuration {
    issuer   = "https://cognito-idp.${var.region}.amazonaws.com/${aws_cognito_user_pool.staff.id}"
    audience = concat([aws_cognito_user_pool_client.web.id], aws_cognito_user_pool_client.test[*].id)
  }
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.desk.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_alias.live.arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 10000
}

resource "aws_apigatewayv2_route" "api" {
  for_each           = local.routes
  api_id             = aws_apigatewayv2_api.desk.id
  route_key          = each.value
  target             = "integrations/${aws_apigatewayv2_integration.api.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.jwt.id
}

resource "aws_cloudwatch_log_group" "access" {
  name              = "/service-desk/${local.name}-access"
  retention_in_days = var.log_retention_days
}

resource "aws_apigatewayv2_stage" "live" {
  api_id      = aws_apigatewayv2_api.desk.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit    = var.api_throttle.rate
    throttling_burst_limit   = var.api_throttle.burst
    detailed_metrics_enabled = true
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.access.arn
    format = jsonencode({
      requestId = "$context.requestId", route = "$context.routeKey", status = "$context.status",
      latency   = "$context.responseLatency", user = "$context.authorizer.claims.username",
      error     = "$context.error.message", authError = "$context.authorizer.error"
    })
  }
}
