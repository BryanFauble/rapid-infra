import os
import sys
from pathlib import Path

# Lambda handlers import their siblings and telemetry.py (which bundling copies in from src/) as
# top-level modules, as they do in the Lambda bundle, so each of these directories is on sys.path
ROOT = Path(__file__).parents[1]
for _dir in (
    ROOT / "src" / "lambda_prepare",
    ROOT / "src" / "lambda_sync",
    ROOT / "src",
    # The Pulumi program's modules (executor.py), which import as it runs them
    ROOT / "infra",
):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

# The Lambda modules create boto3 clients and read their environment when imported, which pytest
# does at collection, before any fixture runs. No real AWS call is ever made; these only let the
# clients be built.
os.environ.update(
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_REGION="us-east-1",
)
os.environ.pop("AWS_PROFILE", None)
