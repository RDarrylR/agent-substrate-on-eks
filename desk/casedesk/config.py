"""Settings, all from environment variables set by the Helm chart."""

import hashlib
import json
import os
from dataclasses import dataclass, field
from urllib.parse import urlparse


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    atespace: str = field(default_factory=lambda: _env("ATESPACE", "casedesk"))
    agent_image: str = field(default_factory=lambda: _env("AGENT_IMAGE"))
    model_id: str = field(default_factory=lambda: _env("BEDROCK_MODEL_ID"))
    region: str = field(default_factory=lambda: _env("AWS_REGION", "us-east-1"))
    # Only set for the local test, where a stub stands in for Bedrock.
    bedrock_endpoint_url: str = field(default_factory=lambda: _env("BEDROCK_ENDPOINT_URL"))
    # Kubernetes Secret that holds the real Bedrock API key.
    key_namespace: str = field(default_factory=lambda: _env("KEY_NAMESPACE", "casedesk"))
    key_secret: str = field(default_factory=lambda: _env("KEY_SECRET", "bedrock-api-key"))
    actor_cpu_millicores: int = field(
        default_factory=lambda: int(_env("ACTOR_CPU_MILLICORES", "1000"))
    )
    actor_memory_mib: int = field(default_factory=lambda: int(_env("ACTOR_MEMORY_MIB", "512")))
    # Only a cold start takes long: the first actor of a template imports everything.
    startup_timeout_seconds: int = field(
        default_factory=lambda: int(_env("STARTUP_TIMEOUT_SECONDS", "120"))
    )
    # Set by the size of the worker pool. The desk only needs it to draw the page.
    agents_per_worker: int = field(default_factory=lambda: int(_env("AGENTS_PER_WORKER", "1")))
    worker_wait_seconds: float = field(
        default_factory=lambda: float(_env("WORKER_WAIT_SECONDS", "300"))
    )

    @property
    def bedrock_host(self) -> str:
        if self.bedrock_endpoint_url:
            return urlparse(self.bedrock_endpoint_url).hostname
        return f"bedrock-runtime.{self.region}.amazonaws.com"

    @property
    def credential_uri(self) -> str:
        return f"ate-secret://k8s.io/default/{self.key_namespace}/{self.key_secret}/api-key"

    def template_spec(self) -> dict:
        """The ActorTemplate, in protojson form."""
        env = {
            "AWS_REGION": self.region,
            "BEDROCK_MODEL_ID": self.model_id,
            # The egress gateway terminates TLS, so the agent has to trust its CA.
            "AWS_CA_BUNDLE": "/run/ate/trust-bundle.pem",
            "SSL_CERT_FILE": "/run/ate/trust-bundle.pem",
            # Never look for AWS credentials. There are none to find.
            "AWS_EC2_METADATA_DISABLED": "true",
        }
        if self.bedrock_endpoint_url:
            env["BEDROCK_ENDPOINT_URL"] = self.bedrock_endpoint_url
        return {
            "workerSelector": {"matchLabels": {"workload": "case-agent"}},
            "containers": [
                {
                    "name": "agent",
                    "image": self.agent_image,
                    "command": ["python", "server.py"],
                    "env": [{"name": k, "value": v} for k, v in env.items()],
                    "volumeMounts": [{"name": "system-info", "mountPath": "/run/ate"}],
                    "wakeupProbe": {
                        "httpGet": {"path": "/readyz", "port": 80},
                        "timeoutSeconds": self.startup_timeout_seconds,
                    },
                }
            ],
            "volumes": [
                {
                    "name": "system-info",
                    "systemInfo": {
                        "dataSources": [
                            {
                                "actorMetadata": {
                                    "items": [
                                        {"field": "ACTOR_METADATA_FIELD_NAME", "path": "actor-name"}
                                    ]
                                }
                            },
                            {
                                "trustBundle": {
                                    "names": ["egress-mitm.ate.dev", "system-roots.ate.dev"],
                                    "path": "trust-bundle.pem",
                                }
                            },
                        ]
                    },
                }
            ],
            "resources": {
                "limits": {
                    "cpuMillicores": self.actor_cpu_millicores,
                    "memoryBytes": self.actor_memory_mib * 1024 * 1024,
                }
            },
            "snapshotConfig": {"preferredFidelity": "SNAPSHOT_FIDELITY_MEMORY"},
        }

    @property
    def template_name(self) -> str:
        """Templates are immutable, so a changed spec gets a new name."""
        digest = hashlib.sha256(json.dumps(self.template_spec(), sort_keys=True).encode())
        return f"case-agent-{digest.hexdigest()[:10]}"

    def egress_policy(self) -> dict:
        """Default deny, except Bedrock, where the gateway swaps in the real key."""
        rule = {
            "hostnames": [self.bedrock_host],
            "effects": {
                "replaceHeaders": [
                    {
                        "header": "Authorization",
                        "prefix": "Bearer ",
                        "credentialUri": self.credential_uri,
                    }
                ]
            },
        }
        plain_http = self.bedrock_endpoint_url.startswith("http://")
        return {
            "metadata": {"name": "default"},
            "rules": [{"http" if plain_http else "https": rule}],
        }
