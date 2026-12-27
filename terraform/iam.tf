# ------------------------------------------------------------------------------
# EKS Pod Identity roles
#
# Three service accounts get AWS access. The agents are not one of them.
# ------------------------------------------------------------------------------

data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "snapshots" {
  statement {
    sid       = "ListSnapshots"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
    resources = [aws_s3_bucket.snapshots.arn]
  }

  statement {
    sid = "ReadWriteSnapshots"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${aws_s3_bucket.snapshots.arn}/*"]
  }
}

data "aws_iam_policy_document" "bedrock_key" {
  # A short-lived Bedrock API key can do what the role that signed it can do.
  statement {
    sid       = "UseBedrockApiKeys"
    actions   = ["bedrock:CallWithBearerToken"]
    resources = ["*"]
  }

  statement {
    sid     = "InvokeModels"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    # Production: list only the inference profile and models you use
    resources = [
      "arn:${data.aws_partition.current.partition}:bedrock:*::foundation-model/*",
      "arn:${data.aws_partition.current.partition}:bedrock:*:${data.aws_caller_identity.current.account_id}:inference-profile/*",
    ]
  }
}

locals {
  pod_roles = {
    # Runs on every node: writes and reads snapshots, pulls agent images from ECR
    atelet = {
      namespace       = "ate-system"
      service_account = "atelet"
      policy          = data.aws_iam_policy_document.snapshots.json
    }
    # The control plane: copies and deletes snapshots
    ate-api-server = {
      namespace       = "ate-system"
      service_account = "ate-api-server"
      policy          = data.aws_iam_policy_document.snapshots.json
    }
    # The only pod with access to Bedrock
    key-minter = {
      namespace       = "casedesk"
      service_account = "key-minter"
      policy          = data.aws_iam_policy_document.bedrock_key.json
    }
  }
}

resource "aws_iam_role" "pod" {
  for_each = local.pod_roles

  name_prefix        = "${substr(var.project_name, 0, 20)}-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "pod" {
  for_each = local.pod_roles

  name_prefix = "${each.key}-"
  role        = aws_iam_role.pod[each.key].id
  policy      = each.value.policy
}

resource "aws_iam_role_policy_attachment" "atelet_ecr" {
  role       = aws_iam_role.pod["atelet"].name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEC2ContainerRegistryPullOnly"
}

resource "aws_eks_pod_identity_association" "pod" {
  for_each = local.pod_roles

  cluster_name    = module.eks.cluster_name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = aws_iam_role.pod[each.key].arn
}
