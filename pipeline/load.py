"""Load bronze CSV objects into Redshift staging with COPY ... IAM_ROLE."""

from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg import sql

from pipeline.config import Config, redshift_endpoint, redshift_password, resolve_role
from pipeline.extract import ExtractResult
from pipeline.spec import BY_NAME

SCHEMA_SQL = Path(__file__).with_name("staging.sql").read_text()


def load_all(cfg: Config, results: list[ExtractResult]) -> list[tuple[str, str, int]]:
    """COPY each object once. Returns ``(table, key, rows_loaded)``."""
    host, port, default_role = redshift_endpoint(cfg)
    role = resolve_role(cfg, default_role)
    loaded: list[tuple[str, str, int]] = []

    with psycopg.connect(
        host=host,
        port=port,
        dbname=cfg.db_name,
        user=cfg.db_user,
        password=redshift_password(),
        autocommit=True,
        connect_timeout=15,
    ) as conn:
        conn.execute(SCHEMA_SQL)

        for result in results:
            if _already_loaded(conn, cfg, result.key):
                loaded.append((result.table, result.key, 0))
                continue

            spec = BY_NAME[result.table]
            statement = sql.SQL(
                "COPY {}.{} ({}) FROM {} IAM_ROLE {} CSV IGNOREHEADER 1"
            ).format(
                sql.Identifier(cfg.schema),
                sql.Identifier(result.table),
                sql.SQL(", ").join(sql.Identifier(column) for column in spec.columns),
                sql.Literal(f"s3://{cfg.bucket}/{result.key}"),
                sql.Literal(role),
            )
            conn.execute(statement)
            conn.execute(
                sql.SQL(
                    "INSERT INTO {}.{} (s3_key, table_name, row_count) "
                    "VALUES (%s, %s, %s)"
                ).format(sql.Identifier(cfg.schema), sql.Identifier("_load_log")),
                (result.key, result.table, result.rows),
            )
            loaded.append((result.table, result.key, result.rows))

    return loaded


def _already_loaded(conn: psycopg.Connection, cfg: Config, key: str) -> bool:
    row = conn.execute(
        sql.SQL("SELECT 1 FROM {}.{} WHERE s3_key = %s").format(
            sql.Identifier(cfg.schema), sql.Identifier("_load_log")
        ),
        (key,),
    ).fetchone()
    return row is not None


def staged_counts(cfg: Config) -> dict[str, int]:
    """Row counts per staging table, for `python -m pipeline status`."""
    host, port, _ = redshift_endpoint(cfg)
    counts: dict[str, int] = {}
    with psycopg.connect(
        host=host,
        port=port,
        dbname=cfg.db_name,
        user=cfg.db_user,
        password=redshift_password(),
        autocommit=True,
        connect_timeout=15,
    ) as conn:
        conn.execute(SCHEMA_SQL)
        for name in BY_NAME:
            try:
                counts[name] = int(
                    conn.execute(
                        sql.SQL("SELECT count(*) FROM {}.{}").format(
                            sql.Identifier(cfg.schema), sql.Identifier(name)
                        )
                    ).fetchone()[0]
                )
            except psycopg.Error:
                counts[name] = -1
        counts["_load_log"] = int(
            conn.execute(
                sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier(cfg.schema), sql.Identifier("_load_log")
                )
            ).fetchone()[0]
        )
    return counts
