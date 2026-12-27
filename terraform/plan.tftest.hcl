# Plans the stack with mocked providers, so it runs without AWS credentials.
# Run it with `make test-terraform`.

mock_provider "aws" {
  mock_data "aws_availability_zones" { defaults = { names = ["us-east-1a", "us-east-1b", "us-east-1c"] } }
  mock_data "aws_caller_identity" { defaults = { account_id = "111122223333", arn = "arn:aws:iam::111122223333:user/x" } }
  mock_data "aws_partition" { defaults = { partition = "aws", dns_suffix = "amazonaws.com" } }
  mock_data "aws_iam_policy_document" { defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" } }
  mock_data "aws_iam_session_context" { defaults = { issuer_arn = "arn:aws:iam::111122223333:user/x" } }
  mock_data "aws_ssm_parameter" { defaults = { value = "1.37.0-20261201" } }
  mock_data "aws_eks_addon_version" { defaults = { version = "v1.0.0-eksbuild.1" } }
}
mock_provider "helm" {}
mock_provider "kubernetes" {}
mock_provider "tls" {}
mock_provider "time" {}
run "plan" {
  command = plan
  assert {
    condition     = length(aws_ecr_repository.substrate) == 12
    error_message = "expected one repository per Substrate image"
  }
  assert {
    condition     = !contains([for r in local.pod_roles : r.service_account], "ateworker")
    error_message = "agents must not get an AWS role"
  }
  assert {
    condition = local.bedrock_resources == [
      "arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-5-6",
      "arn:aws:bedrock:us-east-1:111122223333:inference-profile/global.anthropic.claude-sonnet-5-6",
    ]
    error_message = "the key minter must only reach the configured model"
  }
}
run "plain_model_id" {
  command = plan
  variables {
    bedrock_model_id = "minimax.minimax-m2.1"
  }
  assert {
    condition     = local.bedrock_resources == ["arn:aws:bedrock:*::foundation-model/minimax.minimax-m2.1"]
    error_message = "a model without a profile must not get a profile permission"
  }
}
