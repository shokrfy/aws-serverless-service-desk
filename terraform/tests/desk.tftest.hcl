# Runs against a mocked AWS provider: no account, no credentials, no cost.
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_dynamodb_table" {
    defaults = {
      arn        = "arn:aws:dynamodb:eu-central-1:123456789012:table/mock"
      stream_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/mock/stream/1"
    }
  }
  mock_resource "aws_sqs_queue" {
    defaults = {
      arn = "arn:aws:sqs:eu-central-1:123456789012:mock"
      url = "https://sqs.eu-central-1.amazonaws.com/123456789012/mock"
    }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:eu-central-1:123456789012:mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:eu-central-1:123456789012:function:mock", version = "1" }
  }
  mock_resource "aws_lambda_alias" {
    defaults = { arn = "arn:aws:lambda:eu-central-1:123456789012:function:mock:live" }
  }
  mock_resource "aws_cloudwatch_event_bus" {
    defaults = { arn = "arn:aws:events:eu-central-1:123456789012:event-bus/mock" }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = { arn = "arn:aws:events:eu-central-1:123456789012:rule/mock" }
  }
  mock_resource "aws_sfn_state_machine" {
    defaults = { arn = "arn:aws:states:eu-central-1:123456789012:stateMachine:mock" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-central-1:123456789012:log-group:mock" }
  }
  mock_resource "aws_cloudwatch_metric_alarm" {
    defaults = { arn = "arn:aws:cloudwatch:eu-central-1:123456789012:alarm:mock" }
  }
  mock_resource "aws_cloudwatch_composite_alarm" {
    defaults = { arn = "arn:aws:cloudwatch:eu-central-1:123456789012:alarm:mock" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = {
      arn         = "arn:aws:cloudfront::123456789012:distribution/MOCK"
      domain_name = "mock.cloudfront.net"
    }
  }
  mock_resource "aws_apigatewayv2_api" {
    defaults = {
      api_endpoint  = "https://mock.execute-api.eu-central-1.amazonaws.com"
      execution_arn = "arn:aws:execute-api:eu-central-1:123456789012:mock"
    }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "eu-central-1_Mock12345" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::mock" }
  }
}

run "defaults_are_safe_for_production" {
  assert {
    condition     = aws_dynamodb_table.desk.deletion_protection_enabled && aws_cognito_user_pool.staff.deletion_protection == "ACTIVE"
    error_message = "Data must be protected from terraform destroy unless the environment is disposable."
  }
  assert {
    condition     = !aws_s3_bucket.files.force_destroy
    error_message = "Attachments must not be deleted together with the bucket."
  }
  assert {
    condition     = one(aws_dynamodb_table.desk.point_in_time_recovery).recovery_period_in_days == 35
    error_message = "Production keeps the longest recovery window."
  }
  assert {
    condition     = length(aws_cognito_user_pool_client.test) == 0
    error_message = "The test client must be opt-in."
  }
}

run "every_route_needs_a_token" {
  assert {
    condition     = alltrue([for r in aws_apigatewayv2_route.api : r.authorization_type == "JWT"])
    error_message = "A route without the JWT authorizer is open to the internet."
  }
}

run "buckets_are_private" {
  assert {
    condition = alltrue([
      for b in aws_s3_bucket_public_access_block.private :
      b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets
    ])
    error_message = "Every bucket blocks every kind of public access."
  }
  assert {
    condition     = one(aws_s3_bucket_cors_configuration.files.cors_rule).allowed_origins == toset(["https://mock.cloudfront.net"])
    error_message = "Only our own site may upload from a browser."
  }
}

run "no_function_has_a_wildcard_action" {
  assert {
    condition = alltrue(flatten([
      for f in local.functions : [for s in f.allow : [for a in s.actions : !strcontains(a, "*")]]
    ]))
    error_message = "List the exact actions."
  }
  assert {
    condition = alltrue(flatten([
      for f in local.functions : [for s in f.allow : !contains(s.on, "*") || s.actions == ["states:SendTaskSuccess"]]
    ]))
    error_message = "Only states:SendTaskSuccess may use Resource *, because it has no resource-level permissions."
  }
}

run "roles_carry_the_boundary" {
  assert {
    condition = alltrue([
      for r in aws_iam_role.service : r.permissions_boundary == "arn:aws:iam::123456789012:policy/service-desk-runtime-boundary"
    ])
    error_message = "The deploy role is not allowed to create a role without the boundary."
  }
}

run "browser_policy_is_strict" {
  assert {
    condition = !strcontains(
      one(one(aws_cloudfront_response_headers_policy.security.security_headers_config).content_security_policy).content_security_policy, "unsafe"
    )
    error_message = "No unsafe-inline and no unsafe-eval."
  }
}

run "burn_rate_follows_the_target" {
  variables {
    slo_availability = 99.9
  }
  assert {
    condition     = abs(aws_cloudwatch_metric_alarm.burn["fast-long"].threshold - 0.0144) < 0.00001
    error_message = "14.4 x a 0.1% error budget is 1.44%."
  }
}

run "sla_must_not_shrink_with_priority" {
  command = plan
  variables {
    sla_minutes = { P1 = 60, P2 = 30, P3 = 240, P4 = 1440 }
  }
  expect_failures = [var.sla_minutes]
}

run "a_perfect_slo_is_refused" {
  command = plan
  variables {
    slo_availability = 100
  }
  expect_failures = [var.slo_availability]
}

run "function_module" {
  module {
    source = "./modules/function"
  }
  variables {
    name                 = "x"
    handler              = "x.y"
    package              = { path = "tests/desk.tftest.hcl", hash = "x" }
    policy_json          = "{}"
    permissions_boundary = "arn:aws:iam::123456789012:policy/cap"
    log_group_prefix     = "/x"
    log_retention_days   = 3
    event_driven         = true
    dead_letter_arn      = "arn:aws:sqs:eu-central-1:123456789012:dead"
  }
  assert {
    condition     = aws_iam_role.this.permissions_boundary == "arn:aws:iam::123456789012:policy/cap"
    error_message = "Function roles need the boundary too."
  }
  assert {
    condition     = length(aws_lambda_function_event_invoke_config.this) == 1
    error_message = "An event-driven function needs somewhere to put the events it could not process."
  }
}
