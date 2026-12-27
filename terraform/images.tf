# ------------------------------------------------------------------------------
# ECR repositories and image builds
# ------------------------------------------------------------------------------

locals {
  registry = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.aws_region}.amazonaws.com"

  substrate_images = [
    "ate-bootstrap",
    "ate-idp-server",
    "ateapi",
    "atecontroller",
    "atelet",
    "atenet",
    "ateworker-gvisor",
    "ateworker-microvm",
    "envoy-dataplane",
    "kubernetes-secrets",
    "objectstore-plugin",
    "podcertcontroller",
  ]

  # A new source hash is a new tag, so an edit to the code rolls the pods.
  demo_image_tags = {
    for dir in ["agent", "desk"] : dir => substr(sha256(join("", [
      for f in sort(fileset("${path.module}/../${dir}", "**")) :
      "${f}:${filesha256("${path.module}/../${dir}/${f}")}"
      if !strcontains(f, "__pycache__") && !endswith(f, ".DS_Store")
    ])), 0, 12)
  }
}

resource "aws_ecr_repository" "substrate" {
  for_each = toset(local.substrate_images)

  name         = "${var.project_name}/substrate/${each.key}"
  force_delete = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_repository" "demo" {
  for_each = local.demo_image_tags

  name         = "${var.project_name}/${each.key}"
  force_delete = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

# Agent Substrate has a Helm chart on its main branch but no release with the
# chart in it yet, so build the images from the same commit as the chart.
# When 1.2 is out, delete this and use the published chart and images.
resource "terraform_data" "substrate_images" {
  triggers_replace = [var.substrate_version, local.registry]

  provisioner "local-exec" {
    command = "python3 ${path.module}/../scripts/build_images.py substrate"
    environment = {
      AWS_REGION        = var.aws_region
      REGISTRY          = local.registry
      REPOSITORY        = "${var.project_name}/substrate"
      SUBSTRATE_SOURCE  = abspath("${path.module}/${var.substrate_source_dir}")
      SUBSTRATE_VERSION = var.substrate_version
    }
  }

  depends_on = [aws_ecr_repository.substrate]
}

resource "terraform_data" "demo_image" {
  for_each = local.demo_image_tags

  triggers_replace = [each.value, local.registry]

  provisioner "local-exec" {
    command = "python3 ${path.module}/../scripts/build_images.py demo"
    environment = {
      AWS_REGION = var.aws_region
      REGISTRY   = local.registry
      IMAGE      = "${aws_ecr_repository.demo[each.key].repository_url}:${each.value}"
      CONTEXT    = abspath("${path.module}/../${each.key}")
    }
  }
}

# Substrate requires the agent image to be pinned by digest.
data "aws_ecr_image" "demo" {
  for_each = local.demo_image_tags

  repository_name = aws_ecr_repository.demo[each.key].name
  image_tag       = each.value

  depends_on = [terraform_data.demo_image]
}

locals {
  demo_images = {
    for name, repo in aws_ecr_repository.demo :
    name => "${repo.repository_url}@${data.aws_ecr_image.demo[name].image_digest}"
  }
}
