#!/usr/bin/env python3
"""Provision the AWS resources the RideWave data platform needs, in Floci.

Idempotent: each step looks for the resource before creating it, so the script
can be re-run after a restart or part way through a failed run.

    .venv/bin/python infra/provision.py               # create what is missing
    .venv/bin/python infra/provision.py --verify-only # inventory + COPY probe

Two facts about the emulator shape this file:

* The Redshift cluster is a real PostgreSQL container behind a Redshift-shaped
  control plane. The host and port come from DescribeClusters, not from 5439.
* VPC objects are metadata. Floci stores subnets, route tables and the cluster
  subnet group, and the Redshift security group is not enforced. The objects
  exist so the shape of a real deployment is visible and reviewable; the Docker
  network is what actually carries traffic.

No credential is written into this file. The cluster password is read from
REDSHIFT_MASTER_PASSWORD, from .env, or generated once and appended to .env.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566")
REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")

PROJECT = "rideshare"
BUCKET = "rideshare-data-warehouse"
VPC_NAME = f"{PROJECT}-data-platform-vpc"
IGW_NAME = f"{PROJECT}-data-platform-igw"
PUBLIC_RT_NAME = f"{PROJECT}-public-rt"
PRIVATE_RT_NAME = f"{PROJECT}-private-rt"
SG_NAME = f"{PROJECT}-redshift-sg"
PIPELINE_ROLE = "RidesharePipelineS3Role"
REDSHIFT_ROLE = "RideshareRedshiftS3Role"
PIPELINE_POLICY = "s3-bronze-silver-read-write"
REDSHIFT_POLICY = "s3-silver-read"
SUBNET_GROUP = f"{PROJECT}-warehouse-subnets"
CLUSTER = "rideshare-warehouse"
DB_NAME = "rideshare_dw"
DB_USER = "dwadmin"

VPC_CIDR = "10.20.0.0/16"
PUBLIC_SUBNETS = (("10.20.0.0/24", "us-east-1a"), ("10.20.1.0/24", "us-east-1b"))
PRIVATE_SUBNETS = (("10.20.10.0/24", "us-east-1a"), ("10.20.11.0/24", "us-east-1b"))

STATUS: list[tuple[str, str, str, str]] = []


def record(layer: str, name: str, state: str, detail: str = "") -> None:
    """Remember one result and show it as it happens."""
    STATUS.append((layer, name, state, detail))
    suffix = f"  {detail}" if detail else ""
    print(f"[{state:<7}] {layer:<8} {name}{suffix}")


def clients() -> dict:
    kwargs = dict(
        endpoint_url=ENDPOINT,
        region_name=REGION,
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
    )
    return {
        "s3": boto3.client("s3", **kwargs),
        "iam": boto3.client("iam", **kwargs),
        "ec2": boto3.client("ec2", **kwargs),
        "redshift": boto3.client("redshift", **kwargs),
        "sts": boto3.client("sts", **kwargs),
    }


def error_code(exc: ClientError) -> str:
    return exc.response["Error"]["Code"]


def tag(ec2, resource_id: str, name: str) -> None:
    ec2.create_tags(Resources=[resource_id], Tags=[{"Key": "Name", "Value": name}])


def find_by_name(ec2, describe: str, name: str) -> str | None:
    if describe == "vpc":
        vpcs = ec2.describe_vpcs(Filters=[{"Name": "tag:Name", "Values": [name]}])["Vpcs"]
        return vpcs[0]["VpcId"] if vpcs else None
    if describe == "subnet":
        subnets = ec2.describe_subnets(Filters=[{"Name": "tag:Name", "Values": [name]}])["Subnets"]
        return subnets[0]["SubnetId"] if subnets else None
    if describe == "route-table":
        tables = ec2.describe_route_tables(
            Filters=[{"Name": "tag:Name", "Values": [name]}]
        )["RouteTables"]
        return tables[0]["RouteTableId"] if tables else None
    if describe == "internet-gateway":
        gateways = ec2.describe_internet_gateways(
            Filters=[{"Name": "tag:Name", "Values": [name]}]
        )["InternetGateways"]
        return gateways[0]["InternetGatewayId"] if gateways else None
    raise ValueError(f"unsupported lookup {describe}")


# --------------------------------------------------------------------------- network


def ensure_vpc(ec2) -> str:
    vpc_id = find_by_name(ec2, "vpc", VPC_NAME)
    if vpc_id:
        record("network", VPC_NAME, "exists", vpc_id)
        return vpc_id
    vpc_id = ec2.create_vpc(CidrBlock=VPC_CIDR)["Vpc"]["VpcId"]
    tag(ec2, vpc_id, VPC_NAME)
    ec2.modify_vpc_attribute(VpcId=vpc_id, EnableDnsSupport={"Value": True})
    ec2.modify_vpc_attribute(VpcId=vpc_id, EnableDnsHostnames={"Value": True})
    record("network", VPC_NAME, "created", f"{vpc_id} {VPC_CIDR}")
    return vpc_id


def ensure_internet_gateway(ec2, vpc_id: str) -> str:
    igw_id = find_by_name(ec2, "internet-gateway", IGW_NAME)
    if igw_id:
        record("network", IGW_NAME, "exists", igw_id)
        return igw_id
    igw_id = ec2.create_internet_gateway()["InternetGateway"]["InternetGatewayId"]
    tag(ec2, igw_id, IGW_NAME)
    ec2.attach_internet_gateway(InternetGatewayId=igw_id, VpcId=vpc_id)
    record("network", IGW_NAME, "created", igw_id)
    return igw_id


def ensure_subnets(ec2, vpc_id: str) -> tuple[list[str], list[str]]:
    public_ids, private_ids = [], []
    for cidr, zone in PUBLIC_SUBNETS:
        name = f"{PROJECT}-public-subnet-{zone[-2:]}"
        subnet_id = find_by_name(ec2, "subnet", name)
        if subnet_id:
            record("network", name, "exists", subnet_id)
        else:
            subnet_id = ec2.create_subnet(
                VpcId=vpc_id, CidrBlock=cidr, AvailabilityZone=zone
            )["Subnet"]["SubnetId"]
            tag(ec2, subnet_id, name)
            ec2.modify_subnet_attribute(
                SubnetId=subnet_id, MapPublicIpOnLaunch={"Value": True}
            )
            record("network", name, "created", f"{subnet_id} {cidr} {zone}")
        public_ids.append(subnet_id)

    for cidr, zone in PRIVATE_SUBNETS:
        name = f"{PROJECT}-private-subnet-{zone[-2:]}"
        subnet_id = find_by_name(ec2, "subnet", name)
        if subnet_id:
            record("network", name, "exists", subnet_id)
        else:
            subnet_id = ec2.create_subnet(
                VpcId=vpc_id, CidrBlock=cidr, AvailabilityZone=zone
            )["Subnet"]["SubnetId"]
            tag(ec2, subnet_id, name)
            record("network", name, "created", f"{subnet_id} {cidr} {zone}")
        private_ids.append(subnet_id)

    return public_ids, private_ids


def associated_subnets(ec2, route_table_id: str) -> set[str]:
    tables = ec2.describe_route_tables(RouteTableIds=[route_table_id])["RouteTables"]
    return {a["SubnetId"] for a in tables[0].get("Associations", []) if "SubnetId" in a}


def ensure_public_route_table(ec2, vpc_id: str, igw_id: str, subnets: list[str]) -> str:
    route_table_id = find_by_name(ec2, "route-table", PUBLIC_RT_NAME)
    if route_table_id:
        record("network", PUBLIC_RT_NAME, "exists", route_table_id)
    else:
        route_table_id = ec2.create_route_table(VpcId=vpc_id)["RouteTable"]["RouteTableId"]
        tag(ec2, route_table_id, PUBLIC_RT_NAME)
        record("network", PUBLIC_RT_NAME, "created", route_table_id)

    try:
        ec2.create_route(
            RouteTableId=route_table_id,
            DestinationCidrBlock="0.0.0.0/0",
            GatewayId=igw_id,
        )
        record("network", f"{PUBLIC_RT_NAME} default route", "created", igw_id)
    except ClientError as exc:
        if error_code(exc) == "RouteAlreadyExists":
            record("network", f"{PUBLIC_RT_NAME} default route", "exists", igw_id)
        else:
            raise

    associated = associated_subnets(ec2, route_table_id)
    for subnet_id in subnets:
        if subnet_id in associated:
            continue
        ec2.associate_route_table(RouteTableId=route_table_id, SubnetId=subnet_id)
        record("network", f"{PUBLIC_RT_NAME} -> {subnet_id}", "created")
    return route_table_id


def ensure_private_route_tables(ec2, vpc_id: str, subnets: list[str]) -> list[str]:
    """One table per private subnet, as a real multi-AZ layout would have."""
    route_table_ids = []
    for subnet_id, (_, zone) in zip(subnets, PRIVATE_SUBNETS):
        name = f"{PRIVATE_RT_NAME}-{zone[-2:]}"
        route_table_id = find_by_name(ec2, "route-table", name)
        if route_table_id:
            record("network", name, "exists", route_table_id)
        else:
            route_table_id = ec2.create_route_table(VpcId=vpc_id)["RouteTable"]["RouteTableId"]
            tag(ec2, route_table_id, name)
            record("network", name, "created", route_table_id)
        if subnet_id not in associated_subnets(ec2, route_table_id):
            ec2.associate_route_table(RouteTableId=route_table_id, SubnetId=subnet_id)
            record("network", f"{name} -> {subnet_id}", "created")
        route_table_ids.append(route_table_id)
    return route_table_ids


def ensure_s3_endpoint(ec2, vpc_id: str, route_table_ids: list[str]) -> str:
    service = f"com.amazonaws.{REGION}.s3"
    endpoints = ec2.describe_vpc_endpoints(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "service-name", "Values": [service]},
        ]
    )["VpcEndpoints"]
    if endpoints:
        record("network", "s3 gateway endpoint", "exists", endpoints[0]["VpcEndpointId"])
        return endpoints[0]["VpcEndpointId"]
    endpoint = ec2.create_vpc_endpoint(
        VpcId=vpc_id,
        ServiceName=service,
        VpcEndpointType="Gateway",
        RouteTableIds=route_table_ids,
    )["VpcEndpoint"]
    record("network", "s3 gateway endpoint", "created", endpoint["VpcEndpointId"])
    return endpoint["VpcEndpointId"]


def ensure_security_group(ec2, vpc_id: str) -> str:
    groups = ec2.describe_security_groups(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "group-name", "Values": [SG_NAME]},
        ]
    )["SecurityGroups"]
    if groups:
        group_id = groups[0]["GroupId"]
        record("network", SG_NAME, "exists", group_id)
    else:
        group_id = ec2.create_security_group(
            GroupName=SG_NAME,
            Description="Redshift cluster: 5439 from inside the VPC",
            VpcId=vpc_id,
        )["GroupId"]
        record("network", SG_NAME, "created", group_id)

    try:
        ec2.authorize_security_group_ingress(
            GroupId=group_id,
            IpPermissions=[
                {
                    "IpProtocol": "tcp",
                    "FromPort": 5439,
                    "ToPort": 5439,
                    "IpRanges": [{"CidrIp": VPC_CIDR, "Description": "in-VPC clients"}],
                }
            ],
        )
        record("network", f"{SG_NAME} ingress 5439", "created", VPC_CIDR)
    except ClientError as exc:
        if error_code(exc) == "InvalidPermission.Duplicate":
            record("network", f"{SG_NAME} ingress 5439", "exists", VPC_CIDR)
        else:
            raise
    return group_id


# --------------------------------------------------------------------------- storage


def ensure_bucket(s3) -> None:
    try:
        s3.head_bucket(Bucket=BUCKET)
        record("storage", BUCKET, "exists")
    except ClientError as exc:
        if error_code(exc) not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        s3.create_bucket(Bucket=BUCKET)
        record("storage", BUCKET, "created", f"s3://{BUCKET}")

    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    record("storage", "versioning", "enabled")

    s3.put_public_access_block(
        Bucket=BUCKET,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    record("storage", "public access blocked", "enabled")

    try:
        s3.put_bucket_encryption(
            Bucket=BUCKET,
            ServerSideEncryptionConfiguration={
                "Rules": [
                    {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            },
        )
        record("storage", "default encryption", "enabled", "AES256")
    except ClientError as exc:
        record("storage", "default encryption", "skipped", error_code(exc))

    lifecycle = {
        "Rules": [
            {
                "ID": "abort-incomplete-multipart-uploads",
                "Status": "Enabled",
                "Filter": {"Prefix": ""},
                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
            },
            {
                "ID": "expire-noncurrent-versions",
                "Status": "Enabled",
                "Filter": {"Prefix": ""},
                "NoncurrentVersionExpiration": {"NoncurrentDays": 30},
            },
        ]
    }
    try:
        s3.put_bucket_lifecycle_configuration(
            Bucket=BUCKET, LifecycleConfiguration=lifecycle
        )
        record("storage", "lifecycle", "enabled", "abort MPU 7d, old versions 30d")
    except ClientError as exc:
        record("storage", "lifecycle", "skipped", error_code(exc))


# --------------------------------------------------------------------------- identity


def ensure_role(iam, name: str, service: str, description: str) -> dict:
    try:
        role = iam.get_role(RoleName=name)["Role"]
        record("iam", name, "exists", role["Arn"])
        return role
    except ClientError as exc:
        if error_code(exc) != "NoSuchEntity":
            raise
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": service},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    role = iam.create_role(
        RoleName=name,
        AssumeRolePolicyDocument=json.dumps(trust),
        Description=description,
    )["Role"]
    record("iam", name, "created", role["Arn"])
    return role


def ensure_iam(iam) -> tuple[str, str]:
    pipeline = ensure_role(
        iam,
        PIPELINE_ROLE,
        "ec2.amazonaws.com",
        "Extractor and Spark: read bronze, read and write silver",
    )
    pipeline_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ListBucket",
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": f"arn:aws:s3:::{BUCKET}",
            },
            {
                "Sid": "ReadBronzeWriteSilver",
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:AbortMultipartUpload",
                ],
                "Resource": [
                    f"arn:aws:s3:::{BUCKET}/bronze/*",
                    f"arn:aws:s3:::{BUCKET}/silver/*",
                ],
            },
        ],
    }
    iam.put_role_policy(
        RoleName=PIPELINE_ROLE,
        PolicyName=PIPELINE_POLICY,
        PolicyDocument=json.dumps(pipeline_policy),
    )
    record("iam", f"{PIPELINE_ROLE}/{PIPELINE_POLICY}", "applied", "bronze rw, silver rw")

    redshift_role = ensure_role(
        iam,
        REDSHIFT_ROLE,
        "redshift.amazonaws.com",
        "Redshift COPY: read the silver layer only",
    )
    redshift_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ListSilverPrefix",
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": f"arn:aws:s3:::{BUCKET}",
                "Condition": {"StringLike": {"s3:prefix": ["silver/*"]}},
            },
            {
                "Sid": "ReadSilverObjects",
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": f"arn:aws:s3:::{BUCKET}/silver/*",
            },
        ],
    }
    iam.put_role_policy(
        RoleName=REDSHIFT_ROLE,
        PolicyName=REDSHIFT_POLICY,
        PolicyDocument=json.dumps(redshift_policy),
    )
    record("iam", f"{REDSHIFT_ROLE}/{REDSHIFT_POLICY}", "applied", "silver ro")
    return pipeline["Arn"], redshift_role["Arn"]


# --------------------------------------------------------------------------- warehouse


def master_password() -> str:
    from_env = os.environ.get("REDSHIFT_MASTER_PASSWORD")
    if from_env:
        return from_env

    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            if line.startswith("REDSHIFT_MASTER_PASSWORD="):
                return line.split("=", 1)[1].strip()

    body = "".join(c for c in secrets.token_urlsafe(32) if c.isalnum())[:24]
    password = f"Dw{body}9"
    prefix = "" if not dotenv.exists() or dotenv.read_text().endswith("\n") else "\n"
    with dotenv.open("a") as handle:
        handle.write(
            f"{prefix}\n# Generated by infra/provision.py; .env is git-ignored.\n"
            f"REDSHIFT_MASTER_PASSWORD={password}\n"
        )
    record("warehouse", "master password", "generated", ".env")
    return password


def ensure_subnet_group(redshift, private_subnets: list[str]) -> str:
    try:
        groups = redshift.describe_cluster_subnet_groups(
            ClusterSubnetGroupName=SUBNET_GROUP
        )["ClusterSubnetGroups"]
        record("warehouse", SUBNET_GROUP, "exists", groups[0]["ClusterSubnetGroupName"])
    except ClientError as exc:
        if error_code(exc) != "ClusterSubnetGroupNotFoundFault":
            raise
        redshift.create_cluster_subnet_group(
            ClusterSubnetGroupName=SUBNET_GROUP,
            Description="Private subnets for the warehouse cluster",
            SubnetIds=private_subnets,
        )
        record("warehouse", SUBNET_GROUP, "created", f"{len(private_subnets)} private subnets")
    return SUBNET_GROUP


def ensure_cluster(redshift, group_id: str, role_arn: str) -> dict:
    try:
        cluster = redshift.describe_clusters(ClusterIdentifier=CLUSTER)["Clusters"][0]
        record("warehouse", CLUSTER, "exists", cluster["ClusterStatus"])
    except ClientError as exc:
        if error_code(exc) != "ClusterNotFound":
            raise
        redshift.create_cluster(
            ClusterIdentifier=CLUSTER,
            NodeType="dc2.large",
            DBName=DB_NAME,
            MasterUsername=DB_USER,
            MasterUserPassword=master_password(),
            ClusterSubnetGroupName=SUBNET_GROUP,
            VpcSecurityGroupIds=[group_id],
            PubliclyAccessible=True,
            IamRoles=[role_arn],
            DefaultIamRoleArn=role_arn,
            AutomatedSnapshotRetentionPeriod=7,
        )
        record("warehouse", CLUSTER, "created", "dc2.large, single node")

    deadline = time.time() + 300
    last = None
    while time.time() < deadline:
        cluster = redshift.describe_clusters(ClusterIdentifier=CLUSTER)["Clusters"][0]
        status = cluster["ClusterStatus"]
        if status != last:
            record("warehouse", f"{CLUSTER} status", status)
            last = status
        if status == "available":
            return cluster
        if status in {"failed", "incompatible-network", "unavailable"}:
            raise SystemExit(f"cluster entered {status}")
        time.sleep(5)
    raise SystemExit("cluster did not reach available within 300s")


def ensure_database(redshift, password: str) -> str:
    """Create the cluster database the control plane does not create for us.

    Floci starts the cluster container with its own default database and drops
    DBName from DescribeClusters, so the warehouse database is created once over
    the PostgreSQL wire protocol. Real Redshift creates it during CreateCluster.
    """
    import psycopg
    from psycopg import sql

    endpoint = redshift.describe_clusters(ClusterIdentifier=CLUSTER)["Clusters"][0]["Endpoint"]
    base = dict(
        host=endpoint["Address"],
        port=endpoint["Port"],
        user=DB_USER,
        password=password,
        connect_timeout=15,
    )

    try:
        with psycopg.connect(dbname=DB_NAME, **base):
            record("warehouse", f"database {DB_NAME}", "exists")
            return DB_NAME
    except psycopg.OperationalError:
        pass

    for fallback in ("dev", "postgres"):
        try:
            with psycopg.connect(dbname=fallback, autocommit=True, **base) as conn:
                conn.execute(sql.SQL("create database {}").format(sql.Identifier(DB_NAME)))
                record("warehouse", f"database {DB_NAME}", "created", f"emulator default was {fallback}")
                return DB_NAME
        except psycopg.OperationalError:
            continue
        except psycopg.errors.DuplicateDatabase:
            record("warehouse", f"database {DB_NAME}", "exists")
            return DB_NAME
    raise SystemExit(f"could not connect to the {CLUSTER} cluster to create {DB_NAME}")


# --------------------------------------------------------------------------- verify


def verify(aws: dict, password: str) -> bool:
    """Prove the pieces that matter: inventory, endpoint, and a role-signed COPY."""
    print("\n--- verification ---")
    ok = True

    buckets = [b["Name"] for b in aws["s3"].list_buckets()["Buckets"]]
    found = BUCKET in buckets
    print(f"[{'ok' if found else 'FAIL'}] bucket {BUCKET}")
    ok &= found

    roles = [r["RoleName"] for r in aws["iam"].list_roles()["Roles"]]
    for name in (PIPELINE_ROLE, REDSHIFT_ROLE):
        present = name in roles
        print(f"[{'ok' if present else 'FAIL'}] role {name}")
        ok &= present

    subnets = aws["ec2"].describe_subnets(
        Filters=[{"Name": "vpc-id", "Values": [find_by_name(aws["ec2"], "vpc", VPC_NAME) or ""]}]
    )["Subnets"]
    four = len(subnets) == 4
    print(f"[{'ok' if four else 'FAIL'}] subnets in VPC: {len(subnets)}")
    ok &= four

    cluster = aws["redshift"].describe_clusters(ClusterIdentifier=CLUSTER)["Clusters"][0]
    endpoint = cluster["Endpoint"]
    print(
        f"[ok] cluster {CLUSTER} {cluster['ClusterStatus']} "
        f"{endpoint['Address']}:{endpoint['Port']} db={cluster.get('DBName', DB_NAME)}"
    )
    print(f"[ok] default iam role {cluster.get('DefaultIamRoleArn', '(none)')}")

    probe_key = "silver/probe/probe.csv"
    aws["s3"].put_object(
        Bucket=BUCKET,
        Key=probe_key,
        Body=b"id,note\n1,alpha\n2,beta\n3,gamma\n",
        ContentType="text/csv",
    )
    sql_copy = (
        f"COPY staging.probe FROM 's3://{BUCKET}/{probe_key}' "
        f"IAM_ROLE '{cluster['DefaultIamRoleArn']}' CSV IGNOREHEADER 1"
    )
    import psycopg

    try:
        with psycopg.connect(
            host=endpoint["Address"],
            port=endpoint["Port"],
            dbname=DB_NAME,
            user=DB_USER,
            password=password,
            connect_timeout=15,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("create schema if not exists staging")
                cur.execute(
                    "create table if not exists staging.probe (id bigint, note text)"
                )
                cur.execute("truncate staging.probe")
                cur.execute(sql_copy)
                cur.execute("select count(*) from staging.probe")
                rows = cur.fetchone()[0]
            conn.commit()
        passed = 1
        good = rows == 3
        print(f"[{'ok' if good else 'FAIL'}] COPY through {REDSHIFT_ROLE} loaded {rows}/3 rows")
        ok &= good
    except Exception as exc:  # noqa: BLE001 - report, do not mask
        print(f"[FAIL] COPY through {REDSHIFT_ROLE}: {exc}")
        ok = False

    if os.environ.get("FLOCI_SERVICES_S3_ENFORCE_AUTH", "false").lower() != "true":
        print(
            "[note] S3 authorization policy is not enforced in this emulator "
            "(FLOCI_SERVICES_S3_ENFORCE_AUTH is off), so the COPY above proves "
            "role association and trust, not the policy document."
        )
    return bool(ok)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="skip creation and only run the inventory and COPY probe",
    )
    args = parser.parse_args()

    aws = clients()
    account = aws["sts"].get_caller_identity()["Account"]
    print(f"Floci {ENDPOINT}  account {account}  region {REGION}\n")

    if args.verify_only:
        return 0 if verify(aws, master_password()) else 1

    vpc_id = ensure_vpc(aws["ec2"])
    igw_id = ensure_internet_gateway(aws["ec2"], vpc_id)
    public_subnets, private_subnets = ensure_subnets(aws["ec2"], vpc_id)
    ensure_public_route_table(aws["ec2"], vpc_id, igw_id, public_subnets)
    private_tables = ensure_private_route_tables(aws["ec2"], vpc_id, private_subnets)
    ensure_s3_endpoint(aws["ec2"], vpc_id, private_tables)
    group_id = ensure_security_group(aws["ec2"], vpc_id)

    ensure_bucket(aws["s3"])
    _, redshift_role_arn = ensure_iam(aws["iam"])

    ensure_subnet_group(aws["redshift"], private_subnets)
    cluster = ensure_cluster(aws["redshift"], group_id, redshift_role_arn)
    ensure_database(aws["redshift"], master_password())

    print("\n--- summary ---")
    for layer, name, state, detail in STATUS:
        print(f"{layer:<8} {name:<42} {state:<8} {detail}")

    endpoint = cluster["Endpoint"]
    print(
        f"\ncluster endpoint: {endpoint['Address']}:{endpoint['Port']}  "
        f"db={DB_NAME} user={DB_USER}"
    )
    print(f"password: REDSHIFT_MASTER_PASSWORD (see .env, git-ignored)")

    return 0 if verify(aws, master_password()) else 1


if __name__ == "__main__":
    sys.exit(main())
