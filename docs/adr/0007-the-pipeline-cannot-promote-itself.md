# 7. The pipeline has no keys and cannot promote itself

**Decision.** GitHub Actions gets one-hour credentials through OIDC. There is no access key to leak or rotate. The trust policy accepts one exact subject: this repository, by its permanent id, running in the `demo` environment, which only the `main` branch can use.

**The usual hole.** A pipeline that manages IAM can create an administrator role and use it. Here:
- The deploy role may only create roles that carry the [permissions boundary](../../bootstrap/bootstrap.yaml), which lists the most any function here can ever do.
- It is explicitly denied every IAM action on itself and on the boundary.
- Its other permissions stop at resources named `service-desk-*`. API Gateway, CloudFront and Cognito use generated ids, so those three are open to the whole account. In a company this account would hold nothing else.

**Pull requests** use a second role: read only, and denied ticket data and attachments. Forks get no credentials at all.

**Bootstrap.** Terraform cannot create the role it runs as, or the bucket that holds its state. That small part is one CloudFormation stack that a person deploys once.
