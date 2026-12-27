# ------------------------------------------------------------------------------
# EKS Pod Identity roles
#
# Three service accounts get AWS access. The agents are not one of them.
# ------------------------------------------------------------------------------

# Only this cluster can use a role, and only for its own service account.
data "aws_iam_policy_document" "pod_identity_trust" {
  for_each = local.pod_roles

  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [module.eks.cluster_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [each.value.namespace]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = [each.value.service_account]
    }
  }
}

# atelet uploads and downloads snapshots, and pulls the agent image. It never
# deletes a snapshot.
data "aws_iam_policy_document" "atelet" {
  # Without ListBucket, S3 answers 403 instead of 404 for a missing object.
  statement {
    sid       = "ListSnapshots"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.snapshots.arn]
  }

  statement {
    sid = "ReadWriteSnapshots"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
    ]
    resources = ["${aws_s3_bucket.snapshots.arn}/*"]
  }

  statement {
    sid       = "LogInToEcr"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # This action has no resource-level permissions
  }

  statement {
    sid = "PullAgentImage"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.demo["agent"].arn]
  }
}

# The control plane copies snapshots and deletes the ones that nobody needs.
data "aws_iam_policy_document" "ate_api_server" {
  statement {
    sid       = "ListSnapshots"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.snapshots.arn]
  }

  statement {
    sid = "CopyAndDeleteSnapshots"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
    ]
    resources = ["${aws_s3_bucket.snapshots.arn}/*"]
  }
}

locals {
  # An inference profile ID is a model ID with a geography in front, such as
  # global.anthropic.claude-sonnet-5-6 or us.amazon.nova-2-lite-v1:0.
  bedrock_base_model_id = replace(var.bedrock_model_id, "/^(global|apac|us-gov|[a-z]{2})\\./", "")
  bedrock_uses_profile  = local.bedrock_base_model_id != var.bedrock_model_id

  bedrock_resources = concat(
    # A profile can send the request to other regions, so allow the model in all
    ["arn:${data.aws_partition.current.partition}:bedrock:*::foundation-model/${local.bedrock_base_model_id}"],
    local.bedrock_uses_profile ? [
      "arn:${data.aws_partition.current.partition}:bedrock:${var.aws_region}:${data.aws_caller_identity.current.account_id}:inference-profile/${var.bedrock_model_id}"
    ] : []
  )
}

data "aws_iam_policy_document" "bedrock_key" {
  # A short-lived Bedrock API key can do what the role that signed it can do.
  statement {
    sid       = "UseShortTermApiKeys"
    actions   = ["bedrock:CallWithBearerToken"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "bedrock:bearerTokenType"
      values   = ["SHORT_TERM"]
    }
  }

  statement {
    sid       = "InvokeTheConfiguredModel"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = local.bedrock_resources
  }
}

locals {
  pod_roles = {
    # Runs on every node: writes and reads snapshots, pulls the agent image
    atelet = {
      namespace       = "ate-system"
      service_account = "atelet"
    }
    # The control plane: copies and deletes snapshots
    ate-api-server = {
      namespace       = "ate-system"
      service_account = "ate-api-server"
    }
    # The only pod with access to Bedrock
    key-minter = {
      namespace       = "casedesk"
      service_account = "key-minter"
    }
  }

  pod_policies = {
    atelet         = data.aws_iam_policy_document.atelet.json
    ate-api-server = data.aws_iam_policy_document.ate_api_server.json
    key-minter     = data.aws_iam_policy_document.bedrock_key.json
  }
}

resource "aws_iam_role" "pod" {
  for_each = local.pod_roles

  name_prefix        = "${substr(var.project_name, 0, 20)}-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust[each.key].json
}

resource "aws_iam_role_policy" "pod" {
  for_each = local.pod_roles

  name_prefix = "${each.key}-"
  role        = aws_iam_role.pod[each.key].id
  policy      = local.pod_policies[each.key]
}

resource "aws_eks_pod_identity_association" "pod" {
  for_each = local.pod_roles

  cluster_name    = module.eks.cluster_name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = aws_iam_role.pod[each.key].arn
}
