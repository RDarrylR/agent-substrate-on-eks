"""Generates the gRPC client that the desk image builds in its Dockerfile."""

import os
import sys
import tempfile
from importlib import resources
from pathlib import Path

from grpc_tools import protoc

ROOT = Path(__file__).parent.parent
stubs = tempfile.mkdtemp()
failed = protoc.main(
    [
        "protoc",
        f"-I{ROOT}/desk/proto",
        f"-I{resources.files('grpc_tools') / '_proto'}",
        f"--python_out={stubs}",
        f"--grpc_python_out={stubs}",
        f"{ROOT}/desk/proto/ateapi.proto",
    ]
)
assert not failed, "could not generate the gRPC client"
sys.path[:0] = [stubs, str(ROOT / "desk"), str(ROOT / "agent")]

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("BEDROCK_MODEL_ID", "test-model")
