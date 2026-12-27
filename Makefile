PROJECT_NAME := agent-substrate-demo
AWS_REGION := us-east-1
TF_DIR := terraform

# The commit that both the Helm chart and the images come from. Change
# substrate_version in terraform/variables.tf when you change this.
SUBSTRATE_COMMIT := e25999d9
SUBSTRATE_DIR := .build/substrate

# ------------------------------------------------------------------------------
# Terraform
# ------------------------------------------------------------------------------
.PHONY: init plan apply destroy substrate-source

substrate-source:
	@test -d $(SUBSTRATE_DIR) || git clone --filter=blob:none https://github.com/agent-substrate/substrate.git $(SUBSTRATE_DIR)
	cd $(SUBSTRATE_DIR) && git checkout --quiet $(SUBSTRATE_COMMIT)

init: substrate-source
	cd $(TF_DIR) && terraform init

plan:
	cd $(TF_DIR) && terraform plan

apply:
	cd $(TF_DIR) && terraform apply

destroy:
	cd $(TF_DIR) && terraform destroy

# ------------------------------------------------------------------------------
# Demo
# ------------------------------------------------------------------------------
.PHONY: configure-kubectl forward demo-sleep demo-fleet logs

configure-kubectl:
	aws eks update-kubeconfig --name $(PROJECT_NAME) --region $(AWS_REGION)

forward:
	kubectl port-forward -n casedesk svc/case-desk 8080:80

demo-sleep:
	python3 scripts/demo_sleep.py

demo-fleet:
	python3 scripts/desk.py fleet 12

logs:
	kubectl logs -n casedesk deploy/case-desk -f

# ------------------------------------------------------------------------------
# Checks
# ------------------------------------------------------------------------------
.PHONY: test test-terraform

test:
	python3 -m pytest -q tests

# Plans the whole stack against mocked providers. Needs no AWS account.
test-terraform:
	cd $(TF_DIR) && terraform test
