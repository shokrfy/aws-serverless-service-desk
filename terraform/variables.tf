variable "region" {
  description = "AWS region for everything except CloudFront, which is global."
  type        = string
  default     = "eu-central-1"
}

variable "environment" {
  description = "Environment name. Part of every resource name, so environments can share an account."
  type        = string
  default     = "demo"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,9}$", var.environment))
    error_message = "Use 2 to 10 lowercase letters or digits, starting with a letter."
  }
}

variable "permissions_boundary_name" {
  description = "IAM policy from the bootstrap stack that caps every role created here."
  type        = string
  default     = "service-desk-runtime-boundary"
}

variable "sla_minutes" {
  description = "Minutes allowed per priority. An SLA must not get shorter as the priority gets lower."
  type        = object({ P1 = number, P2 = number, P3 = number, P4 = number })
  default     = { P1 = 240, P2 = 480, P3 = 1440, P4 = 4320 }

  validation {
    condition = (
      var.sla_minutes.P1 >= 1 && var.sla_minutes.P1 <= var.sla_minutes.P2 &&
      var.sla_minutes.P2 <= var.sla_minutes.P3 && var.sla_minutes.P3 <= var.sla_minutes.P4
    )
    error_message = "Each priority needs at least 1 minute, and P1 <= P2 <= P3 <= P4."
  }
}

variable "approval_timeout_seconds" {
  description = "How long an access request waits for a manager before it expires."
  type        = number
  default     = 172800
}

variable "api_throttle" {
  description = "API Gateway limits. This is the cost guard: traffic above it gets a 429 and never reaches Lambda."
  type        = object({ rate = number, burst = number })
  default     = { rate = 50, burst = 25 }
}

variable "slo_availability" {
  description = "Share of API requests that must not fail with a 5xx, in percent."
  type        = number
  default     = 99.5

  validation {
    condition     = var.slo_availability >= 90 && var.slo_availability < 100
    error_message = "Must be from 90 up to, but not including, 100. A 100% target leaves no error budget."
  }
}

variable "canary" {
  description = "Release strategy: this share of traffic goes to the new version for this many minutes first."
  type        = object({ percent = number, minutes = number })
  default     = { percent = 10, minutes = 5 }
}

variable "log_retention_days" {
  description = "Retention of every log group."
  type        = number
  default     = 14
}

variable "alert_email" {
  description = "Address for alarms and ticket notifications. Empty means no subscription."
  type        = string
  default     = ""
  sensitive   = true
}

variable "disposable" {
  description = "True lets `terraform destroy` remove data. Leave it false for anything people depend on."
  type        = bool
  default     = false
}

variable "enable_test_client" {
  description = "Adds a Cognito client the end-to-end tests sign in with. It only works for callers with AWS credentials."
  type        = bool
  default     = false
}
