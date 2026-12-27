# Sleeping agents on EKS: Agent Substrate and Strands Agents

A support desk where every case has its own [Strands](https://strandsagents.com) agent.
An agent that waits for a customer or a supervisor is asleep: it holds no pod, CPU or
memory, only a snapshot in S3. When something happens, it wakes up on any free worker as
the same process, with its conversation still in RAM.

It runs on [Agent Substrate](https://github.com/agent-substrate/substrate) on Amazon EKS.
Terraform deploys all of it, and all the code is Python.

Read the blog post:
[Run Sleeping AI Agents on Amazon EKS with Agent Substrate](https://darryl-ruggles.cloud/agents-on-eks-with-agent-substrate/)

## What it shows

- **Many agents, few pods.** Two workers serve as many cases as you open.
- **No session store.** The Strands conversation is a Python list in memory. Substrate
  snapshots the process, so nothing has to be saved or loaded.
- **No key in the agent.** The agent sends a placeholder to Bedrock. Substrate's egress
  gateway swaps in the real key, and blocks every other destination.

## How a turn works

![How a turn works. case-desk asks the Substrate API to wake the agent on a free worker, sends the message through the router and then puts the agent back to sleep in S3. The agent calls Amazon Bedrock through an egress gateway, which swaps the placeholder key for the real one.](images/how-a-turn-works.png)

A worker has room for exactly one agent because its CPU limit is one and a half times the
agent's. Without limits, Substrate packs agents into the same worker and nothing queues.

Substrate does not decide when an agent sleeps. That is the job of `case-desk`, which
suspends the agent as soon as it has answered. If every worker is busy, the turn waits
in a queue.

| Path | What it is |
| --- | --- |
| `agent/` | The Strands agent and its HTTP server. This is what sleeps. |
| `desk/` | `case-desk`, which wakes agents and puts them to sleep, and `key-minter`, which keeps a short-lived Bedrock API key in a Secret |
| `charts/casedesk/` | Helm chart for the demo: worker pool, desk, key minter |
| `terraform/` | VPC, EKS, S3, RDS, ECR, IAM, image builds, Substrate and the demo |
| `scripts/` | Command line client, the scripted demo and the image builds |
| `tests/` | Unit tests |

## Deploy

You need Terraform 1.10+, the AWS CLI, Docker with buildx, Go, git, kubectl and
Python 3.10+. You also need access to a Bedrock model that supports tool use. The default
is Claude Sonnet 5.6, and you can [use a different model](#use-a-different-model).

```sh
make init     # also checks out Agent Substrate at a fixed commit
make apply    # VPC, EKS, RDS, S3, images, Substrate, demo
make configure-kubectl
make forward  # leave this running
```

`apply` compiles Substrate and pushes its images to your ECR. Substrate's Helm chart is
new and not in a release yet, so chart and images come from one pinned commit of its main
branch. When version 1.2 is out, you can remove `terraform_data.substrate_images` and use
the published chart and images.

**It costs money while it runs.** The main items are the EKS control plane, two
`m7i.large` nodes, a NAT gateway and a `db.t4g.micro` database, plus Bedrock tokens.
Run `make destroy` when you are done.

### Use a different model

The agents use Claude Sonnet 5.6. To use another model, set it in
`terraform/terraform.tfvars` and run `make apply`:

```hcl
bedrock_model_id = "global.anthropic.claude-sonnet-4-6"
```

It can be any model ID or inference profile that you have access to in Bedrock, as long as
it supports tool use. I have only tested the demo with Sonnet 5.6. The IAM role only allows
the model you set here, so cases that you opened with the old model can't answer anymore.

## Try it

```sh
make demo-sleep    # one refund case, asleep between every step
make demo-fleet    # 6 cases at once on 2 workers

python3 scripts/desk.py open "My tent from order NW-1042 has a broken pole."
python3 scripts/desk.py list
python3 scripts/desk.py say case-1a2b3c "Any news?"
python3 scripts/desk.py approve case-1a2b3c
```

`memory_token` in the agent's state is a random value that exists only in the agent's
RAM. If it is the same after a sleep, you are talking to the same process.

## Watch it in a browser

With `make forward` running, open http://localhost:8080. The page shows the workers and
which agent each one hosts, the cases that wait and the cases that sleep. You can open
cases, talk to an agent and approve its refund. **Open 6 cases at once** is the quickest
way to see agents take turns on two workers. Every case calls Bedrock.

### More than one agent per worker

By default a worker has room for one awake agent, which makes the turn-taking easy to see.
Substrate can pack many into one worker, each in its own sandbox. To try that, set this in
`terraform/terraform.tfvars` and run `make apply`:

```hcl
agents_per_worker = 4
```

Terraform makes the workers bigger to match, and the page draws one row per agent. The
nodes need the memory: each worker requests 512 MiB for every agent it has room for.

The page has no login, so keep it behind the port-forward. Its chat history is a copy in
the desk's memory and is gone when the desk restarts. The agents remember on their own.

## Look inside the cluster

`kubectl ate` is Substrate's own CLI. Build it from the commit that is deployed:

```sh
(cd .build/substrate && go install ./cmd/kubectl-ate)
export PATH="$(go env GOPATH)/bin:$PATH"

kubectl get pods -n ate-system
kubectl get pods,workerpools -n casedesk
kubectl ate get workers
kubectl ate get actors -a casedesk
kubectl ate get actor-templates -a casedesk
```

It signs in as the shared `ate-client` ServiceAccount, which Terraform makes an owner of
the Substrate API. That is fine for a demo and too much for a shared cluster.

## Tests

```sh
pip install -r tests/requirements.txt
make test
make init && make test-terraform    # plans the stack with mocked providers
```

To run the whole demo on a local cluster without AWS, install Substrate's
`examples/substrate-dev` chart and then `charts/casedesk` with `stub.enabled=true`. A stub
then stands in for Bedrock. It is not a model: it follows a script, and rejects any
request that does not carry the real key.

`desk/proto/ateapi.proto` is copied from Agent Substrate (Apache License 2.0), at the commit
in the `Makefile`.

## Before you use this for real

This is a demo and not a production setup. I checked it against the AWS Well-Architected
pillars, but it hasn't had a formal review. AWS access follows least privilege where I could:

- The agents have no AWS role and never see the Bedrock key.
- Three service accounts have a role through EKS Pod Identity. Each role only works for its
  own service account in this cluster.
- `key-minter` can call one model, the one in `bedrock_model_id`.
- `atelet` can read and write snapshots and pull the agent image. It can't delete snapshots.
- `ate-api-server` can read, write and delete snapshots, and nothing else.
- Nodes and the database are in private subnets. Disks, the database, the bucket and
  Kubernetes secrets are encrypted, and the bucket only accepts HTTPS.

These are the main concerns to fix or accept first.

### Security

- `case-desk` has no login. A network policy keeps other pods out, but anyone who can use
  `kubectl port-forward` can approve a refund.
- `case-desk` owns the whole Substrate API here, because it creates its own atespace.
  Create atespaces separately and give it the editor role on its own. Also remove
  `ate-client` from `bootstrapOwners`.
- Snapshots hold the agent's whole memory. Protect the bucket like a database, and use your
  own KMS key. The role of `atelet` can read every snapshot, from any node.
- The worker pods run with `SYS_ADMIN`, `NET_ADMIN` and no seccomp profile, because Substrate
  needs that to start sandboxes. gVisor is what separates agents on the same worker. Put
  workers on their own nodes, and don't mix customers that you have to keep apart.
- Substrate's credential provider can read every Secret in the cluster. Its own settings
  limit agents to the `casedesk` namespace, but its Kubernetes permissions don't.
- A new pod can use the network for a moment before its network policies are applied. The VPC
  CNI has a strict mode that blocks everything until then.
- The Kubernetes API endpoint is open to the internet by default. You still need AWS
  credentials to use it. Set `cluster_endpoint_cidrs` to your own IP range.
- The database passwords are in the Terraform state. Use an encrypted remote backend.
- The connection to RDS is encrypted, but the server certificate isn't verified.
- The images aren't rebuilt when their base image gets a security fix. Check the ECR scan
  results and rebuild them regularly.

### Reliability

- There's one NAT gateway, and the database is in a single availability zone without deletion
  protection.
- `case-desk` keeps its locks in memory, so it runs as one replica.
- A snapshot doesn't undo anything outside of it. If an agent issues a refund and crashes before
  its next snapshot, it could issue the refund again. The refunds here aren't real, but for real
  ones keep the approvals and results in a database and use an idempotency key.
- Memory can be lost when the CPU or sandbox version changes. If no worker matches the one
  that took the snapshot, Substrate restores the files only and starts the program again.
  A Substrate upgrade that drops an old sandbox version does the same. Keep one instance type,
  and write anything you can't lose to a database.
- Substrate finds the snapshots using its records in PostgreSQL, so both have to be backed up.
- Substrate's chart is marked as a preview, for new installs only.

### Operations and cost

- EKS control plane logs go to CloudWatch, but there are no alarms, dashboards or VPC flow
  logs.
- Nothing limits how much Bedrock an agent can use. Set an AWS budget.
- The nodes run all the time, even when every agent is asleep.

## License

My code is under the [MIT license](LICENSE). `desk/proto/ateapi.proto` comes from Agent
Substrate and stays under the [Apache License 2.0](LICENSES/Apache-2.0.txt).
