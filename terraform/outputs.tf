output "configure_kubectl" {
  description = "Command that points kubectl at the cluster"
  value       = "aws eks update-kubeconfig --name ${module.eks.cluster_name} --region ${var.aws_region}"
}

output "cluster_name" {
  description = "Name of the EKS cluster"
  value       = module.eks.cluster_name
}

output "snapshot_bucket" {
  description = "Bucket where sleeping agents live"
  value       = aws_s3_bucket.snapshots.id
}
