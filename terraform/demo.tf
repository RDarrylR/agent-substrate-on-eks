# ------------------------------------------------------------------------------
# The case desk demo: worker pool, desk service and Bedrock key minter
# ------------------------------------------------------------------------------

resource "kubernetes_namespace_v1" "casedesk" {
  metadata {
    name = "casedesk"
    labels = {
      # Lets pods in this namespace reach the Substrate API
      "ate.dev/api-access" = "true"
    }
  }

  depends_on = [module.eks, module.vpc]
}

resource "helm_release" "casedesk" {
  name      = "casedesk"
  chart     = "${path.module}/../charts/casedesk"
  namespace = kubernetes_namespace_v1.casedesk.metadata[0].name
  timeout   = 600

  values = [yamlencode({
    region  = var.aws_region
    modelId = var.bedrock_model_id
    workers = var.agent_workers
    # Sets the size of a worker, see charts/casedesk/templates/workerpool.yaml
    agentsPerWorker = var.agents_per_worker
    images = {
      agent  = local.demo_images["agent"]
      desk   = local.demo_images["desk"]
      worker = "${local.registry}/${var.project_name}/substrate/ateworker-gvisor:${var.substrate_version}"
    }
  })]

  depends_on = [helm_release.substrate]
}
