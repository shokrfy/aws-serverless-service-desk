resource "aws_cognito_user_pool" "staff" {
  name                = local.name
  deletion_protection = var.disposable ? "INACTIVE" : "ACTIVE"
  mfa_configuration   = "OPTIONAL"

  # Company tool: IT creates the accounts, nobody can sign up from the internet.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }

  software_token_mfa_configuration {
    enabled = true
  }
}

resource "aws_cognito_user_group" "role" {
  for_each     = { agent = "Works on tickets", manager = "Approves access requests" }
  name         = each.key
  description  = each.value
  user_pool_id = aws_cognito_user_pool.staff.id
}

resource "aws_cognito_user_pool_domain" "staff" {
  domain       = local.auth_domain
  user_pool_id = aws_cognito_user_pool.staff.id
}

# Public client: authorization code with PKCE, no secret in the browser, no implicit flow.
resource "aws_cognito_user_pool_client" "web" {
  name                                 = "web"
  user_pool_id                         = aws_cognito_user_pool.staff.id
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["https://${aws_cloudfront_distribution.site.domain_name}/"]
  logout_urls                          = ["https://${aws_cloudfront_distribution.site.domain_name}/"]
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true
  access_token_validity                = 60
  id_token_validity                    = 60
  refresh_token_validity               = 8

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "hours"
  }
}

resource "aws_cognito_user_pool_client" "test" {
  count                         = var.enable_test_client ? 1 : 0
  name                          = "end-to-end-tests"
  user_pool_id                  = aws_cognito_user_pool.staff.id
  explicit_auth_flows           = ["ALLOW_ADMIN_USER_PASSWORD_AUTH"]
  prevent_user_existence_errors = "ENABLED"
}
