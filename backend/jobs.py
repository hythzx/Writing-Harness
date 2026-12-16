import asyncio
import hashlib
import json
import uuid

from fastapi import HTTPException

from writing_harness import Config, RunRequest, run
from writing_harness.engine import check_budget
from writing_harness.provider import Stop

from .storage import dump, now


def unpack(snapshot):
    return Config.model_validate(
        {
            k: {i: {f: x for f, x in v.items() if f != "version"} for i, v in d.items()}
            for k, d in snapshot.items()
        }
    )


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Jobs:
    def __init__(self, store):
        self.store = store
        self.active = {}
        self.pool = {}
        self.wake = asyncio.Event()

    def submit(self, req, key, parent=None):
        db = self.store
        raw = req.model_dump(mode="json")
        fingerprint = digest(dump([raw, parent]))
        if key:
            if len(key) > 128:
                raise HTTPException(422, "key")
            old = db.one("select * from runs where idem=?", digest(key))
            if old:
                if old["digest"] != fingerprint:
                    raise HTTPException(409, "idempotency_conflict")
                return self.response(old["id"], old["status"])
        s = db.settings()
        if (
            db.one("select count(*) from runs where finished_at is null")[0]
            >= s["queue_limit"]
        ):
            raise HTTPException(429, "queue_full")
        snap = db.snapshot()
        cfg = unpack(snap)
        if (
            req.profile_id not in cfg.profiles
            or req.routing_policy_id not in cfg.policies
        ):
            raise HTTPException(422, "configuration")
        p = cfg.policies[req.routing_policy_id]
        if (
            len(
                {
                    cfg.providers[cfg.models[i].provider].type
                    for route in p.routing.values()
                    for i in route
                }
            )
            != 1
        ):
            raise HTTPException(422, "mixed_mock_live")
        b = req.budget or p.budget
        try:
            check_budget(b, p.budget)
        except Stop:
            raise HTTPException(422, "budget_limit")
        if b.max_calls > s["max_calls"] or b.max_total_tokens > s["max_total_tokens"]:
            raise HTTPException(422, "budget_limit")
        for route in p.routing.values():

            def ready(name):
                m = cfg.models[name]
                provider = cfg.providers[m.provider]
                return (
                    m.enabled
                    and provider.enabled
                    and provider.allow_data
                    and (
                        b.max_estimated_cost_usd is None
                        or None not in (m.input_per_million, m.output_per_million)
                    )
                )

            if not any(map(ready, route)):
                raise HTTPException(422, "route_unavailable")
        i = uuid.uuid4().hex
        raw["config_version"] = digest(dump(snap))
        snapshot = dict(
            config=snap,
            mode=req.mode,
            profile_id=req.profile_id,
            routing_policy_id=req.routing_policy_id,
            budget=b.model_dump(mode="json"),
            version=raw["config_version"],
        )
        with db.db:
            db.db.execute(
                "insert into runs values(?,?,'queued',?,null,?,?,null,?,?)",
                (
                    i,
                    parent,
                    now(),
                    dump(snapshot),
                    req.retention,
                    digest(key) if key else None,
                    fingerprint,
                ),
            )
            db.db.execute(
                "insert into assets values(?,null,?)", (i, dump({"request": raw}))
            )
            db.emit(i, "run.queued", {"status": "queued"})
        self.wake.set()
        return self.response(i, "queued")

    def response(self, i, status):
        return dict(run_id=i, status=status, events_url=f"/api/v1/runs/{i}/events")

    def cancel(self, row):
        i = row["id"]
        with self.store.db:
            if row["status"] == "queued":
                self.store.end(i, "cancelled", {})
            elif row["status"] == "running":
                self.store.db.execute(
                    "update runs set status='cancelling' where id=?", (i,)
                )
                self.store.emit(i, "run.cancelling", {"status": "cancelling"})
                self.active[i].cancel()

    async def execute(self, row):
        db = self.store
        i = row["id"]

        def observe(kind, data):
            with db.db:
                db.emit(i, kind, data)

        try:
            asset = db.asset(i)
            cfg = unpack(json.loads(row["snapshot"])["config"])
            result = await run(
                RunRequest.model_validate(asset["request"]),
                cfg,
                run_id=i,
                observer=observe,
                assets=asset,
                pool=self.pool,
            )
            with db.db:
                asset["text"] = result.text
                db.db.execute("update assets set data=? where run=?", (dump(asset), i))
                db.end(i, result.status, result.model_dump(exclude={"text"}))
        except asyncio.CancelledError:
            with db.db:
                db.end(i, "cancelled", {})
        except Exception:
            with db.db:
                db.end(i, "failed", {"issues": ["internal_error"]})

    async def worker(self):
        db = self.store

        def done(i):
            self.active.pop(i, None)
            with db.db:
                if db.one("select 1 from runs where id=? and status='cancelling'", i):
                    db.end(i, "cancelled", {})
            self.wake.set()

        while True:
            self.wake.clear()
            with db.db:
                db.clean()
                for row in db.all(
                    "select * from runs where status='queued' order by created_at,id limit ?",
                    2 - len(self.active),
                ):
                    i = row["id"]
                    if db.db.execute(
                        "update runs set status='running' where id=? and status='queued'",
                        (i,),
                    ).rowcount:
                        db.emit(i, "run.started", {"status": "running"})
                        self.active[i] = asyncio.create_task(self.execute(row))
                        self.active[i].add_done_callback(lambda t, i=i: done(i))
            try:
                await asyncio.wait_for(self.wake.wait(), 10)
            except TimeoutError:
                pass
