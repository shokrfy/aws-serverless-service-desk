output "site_url" {
  description = "The web app."
  value       = "https://${aws_cloudfront_distribution.site.domain_name}"
}

output "site_bucket" {
  description = "Where the pipeline uploads web/."
  value       = aws_s3_bucket.site.id
}

output "distribution_id" {
  description = "For the cache invalidation after an upload."
  value       = aws_cloudfront_distribution.site.id
}

output "web_config" {
  description = "Public settings the browser needs. Becomes web/config.json."
  value       = { authHost = local.auth_host, clientId = aws_cognito_user_pool_client.web.id }
}

output "release" {
  description = "Input of scripts/release.py."
  value = {
    app      = aws_codedeploy_app.api.name
    group    = aws_codedeploy_deployment_group.api.deployment_group_name
    function = module.function["api"].name
    alias    = aws_lambda_alias.live.name
    version  = module.function["api"].version
  }
}

output "test" {
  description = "Input of the end-to-end tests and the game day."
  value = {
    user_pool   = aws_cognito_user_pool.staff.id
    client      = one(aws_cognito_user_pool_client.test[*].id)
    table       = aws_dynamodb_table.desk.name
    dead_letter = aws_sqs_queue.dead_letters.url
    queue       = aws_sqs_queue.notifications.url
    notify      = module.function["notify"].name
  }
}
