data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name         = "service-desk-${var.environment}"
  account      = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  boundary_arn = "arn:${local.partition}:iam::${local.account}:policy/${var.permissions_boundary_name}"

  # Built from names, not from resource attributes: the site needs the bucket host in its CSP,
  # and the bucket needs the site address in its CORS rule. References both ways would be a cycle.
  files_bucket = "${local.name}-files-${local.account}"
  files_host   = "${local.files_bucket}.s3.${var.region}.amazonaws.com"
  auth_domain  = "service-desk-${var.environment}-${random_id.auth.hex}"
  auth_host    = "${local.auth_domain}.auth.${var.region}.amazoncognito.com"
}

resource "random_id" "auth" {
  byte_length = 4
}
