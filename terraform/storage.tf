# ------------------------------------------------------------------------------
# S3 bucket for actor snapshots
#
# A sleeping agent is only an object in this bucket: its memory and its files.
# Treat it like a database backup.
# ------------------------------------------------------------------------------

resource "aws_s3_bucket" "snapshots" {
  bucket_prefix = "${var.project_name}-snapshots-"
  force_destroy = true # Production: false
}

resource "aws_s3_bucket_public_access_block" "snapshots" {
  bucket                  = aws_s3_bucket.snapshots.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # Production: aws:kms with your own key
    }
  }
}

data "aws_iam_policy_document" "snapshots_tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.snapshots.arn, "${aws_s3_bucket.snapshots.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id
  policy = data.aws_iam_policy_document.snapshots_tls_only.json

  depends_on = [aws_s3_bucket_public_access_block.snapshots]
}

resource "aws_s3_bucket_lifecycle_configuration" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id

  # Do not expire objects by age. A case that sleeps for a month still needs its
  # snapshot. Only clean up uploads that never finished.
  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"
    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# ------------------------------------------------------------------------------
# RDS PostgreSQL for the Substrate control plane
#
# Holds which actors exist and which worker each one is on.
# ------------------------------------------------------------------------------

resource "random_password" "postgres" {
  for_each = toset(["admin", "owner", "readwrite"])

  length  = 32
  special = false # The passwords go into connection URLs
}

resource "aws_db_subnet_group" "substrate" {
  name       = "${var.project_name}-substrate"
  subnet_ids = module.vpc.private_subnets
}

resource "aws_security_group" "postgres" {
  name_prefix = "${var.project_name}-postgres-"
  description = "PostgreSQL from the EKS nodes only"
  vpc_id      = module.vpc.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  security_group_id            = aws_security_group.postgres.id
  referenced_security_group_id = module.eks.node_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_db_instance" "substrate" {
  identifier     = "${var.project_name}-substrate"
  engine         = "postgres"
  engine_version = "17"
  instance_class = "db.t4g.micro"
  db_name        = "substrate"
  username       = "substrate_admin"
  password       = random_password.postgres["admin"].result

  allocated_storage      = 20
  storage_type           = "gp3"
  storage_encrypted      = true
  db_subnet_group_name   = aws_db_subnet_group.substrate.name
  vpc_security_group_ids = [aws_security_group.postgres.id]

  backup_retention_period = 7

  # Production: multi_az, deletion protection and a final snapshot
  multi_az            = false
  skip_final_snapshot = true
  apply_immediately   = true
}
