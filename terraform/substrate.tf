# ------------------------------------------------------------------------------
# Agent Substrate
# ------------------------------------------------------------------------------

locals {
  desk_spiffe_id = "spiffe://cluster.local/ns/casedesk/sa/case-desk"

  # RDS signs with its own CA, which the API server image does not carry, so
  # the connection is encrypted but the server certificate is not verified.
  postgres_url = {
    for user in ["owner", "readwrite"] :
    user => "postgres://substrate_${user}_user:${random_password.postgres[user].result}@${aws_db_instance.substrate.endpoint}/substrate?sslmode=require"
  }

  postgres_setup_sql = file("${path.module}/${var.substrate_source_dir}/pkg/postgressetup/setup.sql")

  # The RDS admin user is not a superuser, and setup.sql needs to act as the
  # owner role (CREATE SCHEMA ... AUTHORIZATION). So create that role first and
  # grant it to the admin. createrole_self_grant had no effect on RDS (PostgreSQL 17.9).
  postgres_owner_sql = <<-EOT
    SELECT 'CREATE ROLE substrate_owner NOLOGIN'
     WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'substrate_owner') \gexec
    GRANT substrate_owner TO CURRENT_USER WITH INHERIT TRUE, SET TRUE;
  EOT
}

resource "kubernetes_namespace_v1" "ate_system" {
  metadata {
    name = "ate-system"
  }

  # Nodes, addons and access entries must exist before anything runs, and must
  # outlive everything when the stack is destroyed.
  depends_on = [module.eks, module.vpc, aws_vpc_endpoint.s3]
}

# ---- Database roles and schema ----

resource "kubernetes_secret_v1" "postgres" {
  for_each = {
    substrate-postgres-owner     = { ownerConnectionString = local.postgres_url["owner"] }
    substrate-postgres-readwrite = { readWriteConnectionString = local.postgres_url["readwrite"] }
    substrate-postgres-setup = {
      PGHOST             = aws_db_instance.substrate.address
      PGUSER             = aws_db_instance.substrate.username
      PGPASSWORD         = random_password.postgres["admin"].result
      PGDATABASE         = aws_db_instance.substrate.db_name
      PGSSLMODE          = "require"
      OWNER_PASSWORD     = random_password.postgres["owner"].result
      READWRITE_PASSWORD = random_password.postgres["readwrite"].result
    }
  }

  metadata {
    name      = each.key
    namespace = kubernetes_namespace_v1.ate_system.metadata[0].name
  }

  data = each.value
}

resource "kubernetes_config_map_v1" "postgres_setup" {
  metadata {
    name      = "substrate-postgres-setup"
    namespace = kubernetes_namespace_v1.ate_system.metadata[0].name
  }

  data = {
    "owner.sql" = local.postgres_owner_sql
    "setup.sql" = local.postgres_setup_sql
  }
}

resource "kubernetes_job_v1" "postgres_setup" {
  metadata {
    # Jobs are immutable, so a new script or database gets a new Job
    name      = "substrate-postgres-setup-${substr(sha256("${local.postgres_owner_sql}${local.postgres_setup_sql}${aws_db_instance.substrate.resource_id}"), 0, 8)}"
    namespace = kubernetes_namespace_v1.ate_system.metadata[0].name
  }

  spec {
    backoff_limit = 5

    template {
      metadata {}

      spec {
        restart_policy = "Never"

        container {
          name  = "psql"
          image = "public.ecr.aws/docker/library/postgres:17"
          command = ["sh", "-c", <<-EOT
            exec psql --single-transaction -v ON_ERROR_STOP=1 \
              -v substrate_schema=substrate \
              -v substrate_owner_role=substrate_owner \
              -v substrate_owner_user=substrate_owner_user \
              -v substrate_owner_password="$OWNER_PASSWORD" \
              -v substrate_readwrite_role=substrate_readwrite \
              -v substrate_readwrite_user=substrate_readwrite_user \
              -v substrate_readwrite_password="$READWRITE_PASSWORD" \
              -f /setup/owner.sql -f /setup/setup.sql
          EOT
          ]

          env_from {
            secret_ref {
              name = kubernetes_secret_v1.postgres["substrate-postgres-setup"].metadata[0].name
            }
          }

          volume_mount {
            name       = "setup"
            mount_path = "/setup"
          }
        }

        volume {
          name = "setup"
          config_map {
            name = kubernetes_config_map_v1.postgres_setup.metadata[0].name
          }
        }
      }
    }
  }

  wait_for_completion = true

  timeouts {
    create = "5m"
  }

  depends_on = [aws_vpc_security_group_ingress_rule.postgres]
}

# ---- The Helm release ----

resource "helm_release" "substrate" {
  name      = "substrate"
  chart     = "${path.module}/${var.substrate_source_dir}/charts/substrate"
  namespace = kubernetes_namespace_v1.ate_system.metadata[0].name
  timeout   = 900

  values = [yamlencode({
    image = {
      registry   = local.registry
      repository = "${var.project_name}/substrate"
      tag        = var.substrate_version
    }

    bootstrap = {
      createKeyPools   = true
      createAuthConfig = true
    }

    # Snapshots go to S3. The location keeps the gs:// scheme on every backend.
    objectStorePlugin = {
      extraEnv = [
        { name = "ATE_STORAGE_BACKEND", value = "s3" },
        { name = "AWS_REGION", value = var.aws_region },
      ]
    }

    ateApi = {
      snapshotLocation = "gs://${aws_s3_bucket.snapshots.id}/snapshots/"
      authorization = {
        # The desk creates its atespace, so it owns the API. Production: create
        # atespaces separately and give the service the editor role on its own.
        # ate-client is the identity that `kubectl ate` uses by default. Anyone who
        # can create a token for it owns the API, so leave it out in production.
        bootstrapOwners = [local.desk_spiffe_id, "system:serviceaccount:ate-system:ate-client"]
      }
    }

    # atelet pulls agent images itself, with the node's own ECR helper
    atelet = {
      imageCredentialProviderBinDir = "/etc/eks/image-credential-provider"
      imageCredentialProviderConfigYAML = yamlencode({
        apiVersion = "kubelet.config.k8s.io/v1"
        kind       = "CredentialProviderConfig"
        providers = [{
          name                 = "ecr-credential-provider"
          apiVersion           = "credentialprovider.kubelet.k8s.io/v1"
          matchImages          = ["*.dkr.ecr.*.amazonaws.com"]
          defaultCacheDuration = "12h"
        }]
      })
    }

    # Only the desk may send requests to agents
    atenetRouter = {
      ingressAllowedSPIFFEIDs = [local.desk_spiffe_id]
      requestParking          = { budget = "15s" }
    }

    # Actors in the casedesk atespace may use Secrets in the casedesk namespace
    credentialProvider = {
      namespacePolicies = [{
        atespace          = "casedesk"
        allowedNamespaces = ["casedesk"]
      }]
    }
  })]

  depends_on = [
    terraform_data.substrate_images,
    kubernetes_job_v1.postgres_setup,
    kubernetes_secret_v1.postgres,
    aws_eks_pod_identity_association.pod,
    aws_iam_role_policy.pod,
    aws_iam_role_policy_attachment.atelet_ecr,
    aws_s3_bucket_public_access_block.snapshots,
    aws_s3_bucket_server_side_encryption_configuration.snapshots,
  ]
}
