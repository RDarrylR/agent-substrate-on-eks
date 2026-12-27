variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Project name used for resource naming"
  type        = string
  default     = "agent-substrate-demo"
}

variable "environment" {
  description = "Environment name (dev, staging, prod)"
  type        = string
  default     = "dev"
}

variable "cluster_version" {
  description = "Kubernetes version. Agent Substrate needs 1.37 or newer for pod certificates."
  type        = string
  default     = "1.37"
}

variable "cluster_endpoint_cidrs" {
  description = "IP ranges that can reach the public endpoint of the Kubernetes API"
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "node_instance_type" {
  description = "Instance type of the worker nodes (x86_64)"
  type        = string
  default     = "m7i.large"
}

variable "node_count" {
  description = "Number of worker nodes"
  type        = number
  default     = 2
}

variable "substrate_version" {
  description = "Image tag for the Agent Substrate build. Change it when you change SUBSTRATE_COMMIT in the Makefile."
  type        = string
  default     = "v1.2.0-dev.e25999d9"
}

variable "substrate_source_dir" {
  description = "Checkout of agent-substrate/substrate, made by `make init`"
  type        = string
  default     = "../.build/substrate"
}

variable "bedrock_model_id" {
  description = "Bedrock model ID or inference profile that the agents use. It must support tool use."
  type        = string
  default     = "global.anthropic.claude-sonnet-5-6"

  validation {
    condition     = !startswith(var.bedrock_model_id, "arn:")
    error_message = "Use the ID of the model or inference profile, not its ARN."
  }
}

variable "agent_workers" {
  description = "Warm worker pods that host the agents that are awake"
  type        = number
  default     = 2
}

variable "agents_per_worker" {
  description = "How many agents can be awake in one worker at the same time, each in its own sandbox"
  type        = number
  default     = 1

  validation {
    condition     = var.agents_per_worker >= 1 && floor(var.agents_per_worker) == var.agents_per_worker
    error_message = "agents_per_worker must be a whole number of at least 1."
  }
}
