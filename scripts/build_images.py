"""Build and push container images. Terraform runs this, see terraform/images.tf.

build_images.py substrate   the Agent Substrate images, with its own ate-setup
build_images.py demo        one of the demo's own images
"""

import fcntl
import os
import subprocess
import sys
import tempfile
from pathlib import Path

AWS_REGION = os.environ["AWS_REGION"]
REGISTRY = os.environ["REGISTRY"]
LOGIN_LOCK = Path(tempfile.gettempdir()) / "casedesk-docker-login.lock"


def run(*command: str, **kwargs) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)


def log_in() -> None:
    password = subprocess.run(
        ["aws", "ecr", "get-login-password", "--region", AWS_REGION],
        check=True,
        capture_output=True,
    ).stdout
    # Terraform starts the builds in parallel, and two logins that save to the
    # macOS keychain at the same time fail with "already exists in the keychain".
    with LOGIN_LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run("docker", "login", "--username", "AWS", "--password-stdin", REGISTRY, input=password)


def build_substrate() -> None:
    # ate-setup skips the build when every image already exists for this version.
    run(
        "go",
        "run",
        "./cmd/ate-setup",
        "publish",
        "release-images",
        "--no-dev-env",
        "--ko-docker-repo",
        f"{REGISTRY}/{os.environ['REPOSITORY']}",
        cwd=os.environ["SUBSTRATE_SOURCE"],
        env={**os.environ, "VERSION": os.environ["SUBSTRATE_VERSION"]},
    )


def build_demo() -> None:
    run(
        "docker",
        "buildx",
        "build",
        "--platform",
        "linux/amd64",
        "--provenance=false",
        "--tag",
        os.environ["IMAGE"],
        "--push",
        os.environ["CONTEXT"],
    )


if __name__ == "__main__":
    build = {"substrate": build_substrate, "demo": build_demo}[sys.argv[1]]
    log_in()
    build()
