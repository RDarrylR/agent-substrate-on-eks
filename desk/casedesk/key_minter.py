"""Keeps a short-lived Bedrock API key in a Kubernetes Secret.

Runs as its own pod with its own IAM role (EKS Pod Identity). It is the only
part of the demo that holds AWS credentials for Bedrock. The Substrate credential
provider reads the Secret, and the egress gateway adds the key to requests.
"""

import base64
import logging
import os
import time
from datetime import timedelta

from aws_bedrock_token_generator import provide_token
from kubernetes import client, config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("key-minter")

NAMESPACE = os.environ.get("KEY_NAMESPACE", "casedesk")
SECRET = os.environ.get("KEY_SECRET", "bedrock-api-key")
REGION = os.environ["AWS_REGION"]
REFRESH_SECONDS = int(os.environ.get("REFRESH_SECONDS", "1800"))


def store(api: client.CoreV1Api, key: str) -> None:
    body = {"data": {"api-key": base64.b64encode(key.encode()).decode()}}
    api.patch_namespaced_secret(SECRET, NAMESPACE, body)


def main() -> None:
    config.load_incluster_config()
    api = client.CoreV1Api()
    while True:
        try:
            # The key also stops working when the role credentials behind it
            # expire, so refresh it far more often than its own lifetime.
            store(api, provide_token(region=REGION, expiry=timedelta(hours=1)))
            log.info("stored a new key, next one in %ds", REFRESH_SECONDS)
            time.sleep(REFRESH_SECONDS)
        except Exception:
            log.exception("could not refresh the key, trying again in 30s")
            time.sleep(30)


if __name__ == "__main__":
    main()
