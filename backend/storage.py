import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config as Migration
from sqlalchemy import create_engine, event

from writing_harness import defaults


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine("sqlite:///" + path)

        @event.listens_for(self.engine, "connect")
        def setup(conn, _):
            conn.execute("pragma journal_mode=WAL")
            conn.execute("pragma foreign_keys=ON")
            conn.execute("pragma busy_timeout=5000")
            conn.execute("pragma secure_delete=ON")

        with self.engine.begin() as conn:
            cfg = Migration()
            cfg.set_main_option(
                "script_location", str(Path(__file__).parent / "migrations")
            )
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        self.pool_conn = self.engine.raw_connection()
        self.db = self.pool_conn.driver_connection
        self.db.row_factory = sqlite3.Row
        with self.db:
            if not self.one("select 1 from config"):
                for k, items in (
                    defaults()
                    .model_dump(mode="json", exclude={"schema_version"})
                    .items()
                ):
                    for i, v in items.items():
                        self.save(k, i, 1, v)
                self.save(
                    "settings",
                    "local",
                    1,
                    dict(
                        ttl_minutes=60,
                        retention_days=30,
                        queue_limit=32,
                        max_calls=100,
                        max_total_tokens=100000,
                    ),
                )
            self.clean()
            for r in self.all(
                "select id from runs where status in ('running','cancelling')"
            ):
                self.end(r["id"], "failed", {"issues": ["interrupted"]})

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def save(self, k, i, n, v):
        self.db.execute(
            "insert into config values(?,?,?,?)", (k, i, n, dump(v) if v else None)
        )

    def items(self, k):
        rows = self.all(
            "select id,max(version) as version,data from config where kind=? group by id",
            k,
        )
        return {
            r["id"]: dict(json.loads(r["data"]), version=r["version"])
            for r in rows
            if r["data"]
        }

    def settings(self):
        return self.items("settings")["local"]

    def snapshot(self):
        return {
            k: self.items(k) for k in ("providers", "models", "profiles", "policies")
        }

    def clean(self):
        self.db.execute("delete from sessions where expires<=?", (time.time(),))
        self.db.execute("delete from assets where expires<=?", (time.time(),))
        self.db.execute(
            "delete from runs where finished_at is not null and julianday(finished_at)<julianday('now',?)",
            ("-" + str(self.settings()["retention_days"]) + " days",),
        )

    def emit(self, i, kind, data):
        seq = self.one("select coalesce(max(seq),0)+1 from events where run=?", i)[0]
        self.db.execute(
            "insert into events values(?,?,?,?)",
            (i, seq, kind, dump(dict(data, run_id=i, seq=seq, at=now()))),
        )

    def end(self, i, status, summary):
        if self.db.execute(
            "update runs set status=?,summary=?,finished_at=? where id=? and finished_at is null",
            (status, dump(summary), now(), i),
        ).rowcount:
            self.db.execute(
                "update assets set expires=? where run=? and (select retention from runs where id=?)='metadata_only'",
                (time.time() + 60 * self.settings()["ttl_minutes"], i, i),
            )
            self.emit(
                i,
                {"failed": "run.failed", "cancelled": "run.cancelled"}.get(
                    status, "run.finished"
                ),
                {"status": status},
            )

    def asset(self, i):
        r = self.one(
            "select data from assets where run=? and (expires is null or expires>?)",
            i,
            time.time(),
        )
        if r:
            return json.loads(r[0])

    def close(self):
        self.pool_conn.close()
        self.engine.dispose()


if __name__ == "__main__":
    import sys

    with (
        sqlite3.connect(
            "file:" + os.environ.get("WH_DB", "data/writing.db") + "?mode=ro", uri=True
        ) as src,
        sqlite3.connect(sys.argv[1]) as dst,
    ):
        src.backup(dst)
        if dst.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("backup")
