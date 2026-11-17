"""Environment, clients and Redshift discovery for the ETL pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

from app.config import settings

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUCKET = "rideshare-data-warehouse"
DEFAULT_ROLE = "RideshareRedshiftS3Role"
DEFAULT_CLUSTER = "rideshare-warehouse"


@dataclass(frozen=True)
class Config:
    bucket: str
    endpoint: str
    region: str
    source_url: str
    state_key: str
    bronze_prefix: str
    schema: str
    cluster: str
    db_name: str
    db_user: str
    role_arn: str | None

    def client(self, service: str):
        return boto3.client(
            service,
            endpoint_url=self.endpoint,
            region_name=self.region,
            aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
            aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
        )


def load() -> Config:
    """Resolve configuration from the environment, defaulting to Floci."""
    source_url = settings.sync_database_url.replace("+psycopg", "")
    return Config(
        bucket=os.environ.get("S3_DATA_BUCKET", DEFAULT_BUCKET),
        endpoint=os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566"),
        region=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        source_url=source_url,
        state_key=os.environ.get("PIPELINE_STATE_KEY", "state/watermarks.json"),
        bronze_prefix=os.environ.get("PIPELINE_BRONZE_PREFIX", "bronze"),
        schema=os.environ.get("PIPELINE_STAGING_SCHEMA", "staging"),
        cluster=os.environ.get("REDSHIFT_CLUSTER_IDENTIFIER", DEFAULT_CLUSTER),
        db_name=os.environ.get("REDSHIFT_DB_NAME", "rideshare_dw"),
        db_user=os.environ.get("REDSHIFT_MASTER_USERNAME", "dwadmin"),
        role_arn=os.environ.get("REDSHIFT_ROLE_ARN"),
    )


def redshift_password() -> str:
    password = os.environ.get("REDSHIFT_MASTER_PASSWORD")
    if password:
        return password
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            if line.startswith("REDSHIFT_MASTER_PASSWORD="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("REDSHIFT_MASTER_PASSWORD is not set; run `make infra` first")


def redshift_endpoint(cfg: Config) -> tuple[str, int, str | None]:
    """Address, port and default IAM role from the running cluster.

    The emulator assigns a dynamic host port and does not bind 5439, so the
    endpoint is always discovered rather than configured.
    """
    client = cfg.client("redshift")
    try:
        cluster = client.describe_clusters(ClusterIdentifier=cfg.cluster)["Clusters"][0]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ClusterNotFound":
            raise SystemExit(f"cluster {cfg.cluster} not found; run `make infra`") from exc
        raise
    if cluster["ClusterStatus"] != "available":
        raise SystemExit(f"cluster {cfg.cluster} is {cluster['ClusterStatus']}")
    endpoint = cluster["Endpoint"]
    return endpoint["Address"], endpoint["Port"], cluster.get("DefaultIamRoleArn")


def resolve_role(cfg: Config, default: str | None) -> str:
    if default:
        return default
    if cfg.role_arn:
        return cfg.role_arn
    return cfg.client("iam").get_role(RoleName=DEFAULT_ROLE)["Role"]["Arn"]
