"""Append current configuration versions without altering historical snapshots."""

import json

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    conn = op.get_bind()
    rows = conn.exec_driver_sql("""
        SELECT kind, id, max(version), data FROM config
        WHERE kind IN ('settings','policies') GROUP BY kind,id
    """).all()
    for kind, key, version, data in rows:
        if data is None:
            continue
        value = json.loads(data)
        if kind == "settings":
            value.pop("max_calls", None)
            value.pop("max_total_tokens", None)
            value.setdefault("global_concurrency", 16)
        else:
            value.pop("budget", None)
        if value != json.loads(data):
            conn.exec_driver_sql(
                "INSERT INTO config VALUES (?,?,?,?)",
                (kind, key, version + 1, json.dumps(value, ensure_ascii=False)),
            )
