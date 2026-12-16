import asyncio
import json
import os
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.exceptions import HTTPException as HTTPError

from writing_harness import RunRequest, defaults
from writing_harness.provider import (
    InferenceRequest,
    MockProvider,
    OpenAIProvider,
    Stop,
    endpoint,
)
from writing_harness.schemas import ID, Model, Policy, Profile, Provider, Schema, Text

from .jobs import Jobs, digest, unpack
from .storage import Store, now

PREFIX = "/api/v1"
origin = os.getenv("WH_ORIGIN", "http://127.0.0.1:8080").rstrip("/")
passwords = PasswordHasher()
attempts = deque()
probes = deque()


@asynccontextmanager
async def lifespan(app):
    global db, jobs, password_hash
    path = Path(os.getenv("WH_DB", "data/writing.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    secret = path.with_suffix(".argon2")
    if not secret.exists():
        password = os.getenv("WH_PASSWORD", "")
        if len(password) < 12:
            raise RuntimeError("Set WH_PASSWORD (12+ characters) for first launch")
        with secret.open("x") as f:
            secret.chmod(0o600)
            f.write(passwords.hash(password))
    password_hash = secret.read_text()
    db = Store(str(path))
    jobs = Jobs(db)
    worker = asyncio.create_task(jobs.worker())
    try:
        yield
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        active = list(jobs.active.values())
        for t in active:
            t.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        db.close()


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=PREFIX + "/openapi.json",
)
from fastapi import APIRouter

api = APIRouter(prefix=PREFIX)


def error(status, code):
    return JSONResponse(
        status_code=status,
        content=dict(code=code, message=code, request_id=secrets.token_hex(8)),
    )


@app.exception_handler(HTTPError)
async def http_error(r, e):
    return error(e.status_code, e.detail)


@app.exception_handler(RequestValidationError)
async def bad_input(r, e):
    return error(422, "invalid_input")


def session(r):
    return db.one(
        "select * from sessions where hash=? and expires>?",
        digest(r.cookies.get("wh", "")),
        time.time(),
    )


@app.middleware("http")
async def protect(r: Request, next):
    path = r.url.path
    if path.startswith("/api/"):
        write = r.method not in ("GET", "HEAD")
        if write:
            if r.headers.get("origin") != origin:
                return error(403, "origin")
            size = r.headers.get("content-length", "0" if r.method == "DELETE" else "")
            if (
                not size.isdigit()
                or int(size) > 1000000
                or "transfer-encoding" in r.headers
            ):
                return error(413, "size")
        if path not in [
            PREFIX + "/auth/login",
            PREFIX + "/health/live",
            PREFIX + "/health/ready",
        ]:
            s = session(r)
            if not s:
                return error(401, "login_required")
            if write and not secrets.compare_digest(
                s["csrf"], r.headers.get("x-csrf-token", "")
            ):
                return error(403, "csrf")
    try:
        res = await next(r)
    except Exception:
        return error(500, "internal_error")
    res.headers["Cache-Control"] = "no-store"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    return res


def throttle(q, n):
    while q and q[0] < time.time() - 60:
        q.popleft()
    if len(q) >= n:
        raise HTTPException(429, "rate_limit")
    q.append(time.time())


@api.get("/health/live")
async def live():
    return {"ok": True}


@api.get("/health/ready")
async def ready():
    return {"ok": bool(db.one("select 1"))}


class Login(BaseModel):
    password: str = Field(max_length=512)


@api.post("/auth/login")
async def login(body: Login):
    throttle(attempts, 6)
    try:
        await asyncio.to_thread(passwords.verify, password_hash, body.password)
    except VerificationError:
        raise HTTPException(401, "invalid_password")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with db.db:
        db.db.execute(
            "insert into sessions values(?,?,?)",
            (digest(token), csrf, time.time() + 43200),
        )
    res = JSONResponse({"csrf": csrf, "user": "admin"})
    res.set_cookie(
        "wh",
        token,
        httponly=True,
        samesite="strict",
        secure=origin.startswith("https:"),
        max_age=43200,
    )
    return res


@api.get("/auth/me")
async def me(r: Request):
    return {"csrf": session(r)["csrf"], "user": "admin"}


@api.post("/auth/logout")
async def logout(r: Request):
    with db.db:
        db.db.execute("delete from sessions where hash=?", (session(r)["hash"],))
    res = JSONResponse({})
    res.delete_cookie("wh")
    return res


class Settings(Schema):
    ttl_minutes: int = Field(ge=1, le=1440)
    retention_days: int = Field(ge=1, le=3650)
    queue_limit: int = Field(ge=1, le=100)
    max_calls: int = Field(ge=1, le=500)
    max_total_tokens: int = Field(ge=1, le=2000000)


@api.get("/settings")
async def settings():
    return db.settings()


@api.patch("/settings")
async def change_settings(body: dict):
    old = db.settings()
    if body.get("version") != old["version"]:
        raise HTTPException(409, "version")
    v = old.pop("version")
    body.pop("version")
    try:
        updated = Settings(**(old | body))
    except ValidationError:
        raise HTTPException(422, "settings")
    with db.db:
        db.save("settings", "local", v + 1, updated.model_dump())
    return db.settings()


@api.post("/runs", status_code=202)
async def submit(body: RunRequest, r: Request):
    return jobs.submit(body, r.headers.get("idempotency-key"))


def row(i):
    result = db.one("select * from runs where id=?", i)
    if not result:
        raise HTTPException(404, "not_found")
    return result


def asset(i):
    row(i)
    a = db.asset(i)
    if not a:
        raise HTTPException(410, "expired")
    return a


def info(x, full=False):
    s = json.loads(x["snapshot"])
    result = {
        k: x[k]
        for k in ("id", "created_at", "finished_at", "status", "retention", "parent")
    }
    result.update(
        summary=json.loads(x["summary"] or "{}"),
        mode=s["mode"],
        profile_id=s["profile_id"],
        routing_policy_id=s["routing_policy_id"],
    )
    if full:
        result.update(
            snapshot=s,
            assets=db.asset(x["id"]),
            events=[
                dict(json.loads(e["data"]), kind=e["kind"])
                for e in db.all(
                    "select * from events where run=? order by seq", x["id"]
                )
            ],
            revisions=[
                dict(r, origin="manual_revision", validation_status="unverified")
                for r in db.all(
                    "select * from revisions where run=? order by created_at", x["id"]
                )
            ],
        )
    return result


@api.get("/runs")
async def history(
    status: str = "",
    since: str = "",
    until: str = "",
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    where = " from runs where (?='' or status=?) and created_at>=? and (?='' or created_at<?)"
    args = (status, status, since, until, until)
    return dict(
        total=db.one("select count(*)" + where, *args)[0],
        items=[
            info(x)
            for x in db.all(
                "select *"
                + where
                + " order by created_at desc,id desc limit ? offset ?",
                *args,
                limit,
                offset,
            )
        ],
    )


@api.get("/runs/{i}")
async def detail(i: str):
    return info(row(i), True)


@api.get("/runs/{i}/result")
async def result(i: str):
    return dict(info(row(i)), text=asset(i).get("text"))


@api.get("/runs/{i}/modules")
async def modules(i: str):
    a = asset(i)
    return {k: a.get(k) for k in ["plan", "ir", "candidates", "coordination"]}


@api.post("/runs/{i}/cancel")
async def cancel(i: str):
    jobs.cancel(row(i))
    return info(row(i))


@api.post("/runs/{i}/retry", status_code=202)
async def retry(i: str, r: Request):
    if not row(i)["finished_at"]:
        raise HTTPException(409, "busy")
    return jobs.submit(
        RunRequest.model_validate(asset(i)["request"]),
        r.headers.get("idempotency-key"),
        i,
    )


@api.post("/runs/{i}/revisions")
async def revise(i: str, content: Text = Body(embed=True)):
    if not row(i)["finished_at"] or not asset(i).get("text"):
        raise HTTPException(409, "no_result")
    with db.db:
        db.db.execute(
            "insert into revisions values(?,?,?,?)",
            (secrets.token_hex(16), i, now(), content),
        )
    return {"origin": "manual_revision", "validation_status": "unverified"}


@api.delete("/runs/{i}")
async def remove(i: str):
    if not row(i)["finished_at"]:
        raise HTTPException(409, "busy")
    with db.db:
        db.db.execute("delete from runs where id=?", (i,))
    return {}


@api.get("/runs/{i}/events")
async def stream(i: str, r: Request, after: int = Query(0, ge=0)):
    row(i)
    last = r.headers.get("last-event-id", str(after))
    if not last.isdigit() or len(last) > 12:
        raise HTTPException(422, "cursor")

    async def events(seq):
        ticks = 0
        while session(r):
            current = db.one("select finished_at from runs where id=?", i)
            if not current:
                return
            for e in db.all(
                "select * from events where run=? and seq>? order by seq", i, seq
            ):
                seq = e["seq"]
                yield f"id: {seq}\nevent: {e['kind']}\ndata: {e['data']}\n\n"
            if current[0]:
                return
            ticks += 1
            if ticks % 40 == 0:
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(
        events(int(last)),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@api.post("/providers/{i}/test")
async def probe(i: str):
    throttle(probes, 4)
    cfg = unpack(db.snapshot())
    p = cfg.providers.get(i)
    model = next(
        (m for m in cfg.models.values() if m.provider == i and m.enabled), None
    )
    if not model or not p or not p.enabled:
        raise HTTPException(422, "missing_model")
    model.max_output_tokens = 16
    try:
        adapter = MockProvider() if p.type == "mock" else OpenAIProvider()
        await asyncio.wait_for(
            adapter.generate(
                InferenceRequest(
                    "global_coordinate",
                    model,
                    p,
                    [{"role": "user", "content": "Return JSON {}"}],
                    {"type": "object", "properties": {}},
                    {},
                    8,
                )
            ),
            8,
        )
    except Stop as e:
        raise HTTPException(422, e.code)
    except TimeoutError:
        raise HTTPException(422, "timeout")
    return {"ok": True}


def register(kind, cls):
    path = "/" + ("routing-policies" if kind == "policies" else kind)

    def item(i):
        v = db.items(kind).get(i)
        if not v:
            raise HTTPException(404, "not_found")
        return v

    async def write(i, body, method):
        old = db.items(kind).get(i)
        if method == "POST":
            if db.one("select 1 from config where kind=? and id=?", kind, i):
                raise HTTPException(409, "duplicate_id")
        else:
            old = item(i)
            if kind == "profiles" and i in defaults().profiles:
                raise HTTPException(403, "builtin")
            if body.pop("version", None) != old["version"]:
                raise HTTPException(409, "version")
        version = (old or {}).get("version", 0) + 1
        try:
            value = None
            if method != "DELETE":
                value = cls.model_validate(
                    {k: v for k, v in ((old or {}) | body).items() if k != "version"}
                ).model_dump(mode="json")
                if cls == Provider and value["type"] != "mock":
                    await asyncio.wait_for(endpoint(value["base_url"]), 5)
            if (
                db.one(
                    "select coalesce(max(version),0) from config where kind=? and id=?",
                    kind,
                    i,
                )[0]
                != version - 1
            ):
                raise HTTPException(409, "version")
            snap = db.snapshot()
            if value:
                snap[kind][i] = value
            else:
                del snap[kind][i]
            unpack(snap)
        except (ValueError, Stop, TimeoutError):
            raise HTTPException(422, "configuration")
        with db.db:
            db.save(kind, i, version, value)
        return item(i) if value else {}

    async def listing():
        return db.items(kind)

    async def get(i: str):
        return item(i)

    async def versions(i: str):
        return [
            dict(version=v[0], data=json.loads(v[1]))
            for v in db.all(
                "select version,data from config where kind=? and id=? and data is not null order by version desc",
                kind,
                i,
            )
        ]

    async def create(body: dict):
        try:
            i = TypeAdapter(ID).validate_python(body.pop("id", None))
        except ValidationError:
            raise HTTPException(422, "invalid_id")
        return await write(i, body, "POST")

    async def patch(i: str, body: dict):
        return await write(i, body, "PATCH")

    async def delete(i: str, version: int):
        return await write(i, {"version": version}, "DELETE")

    for method, suffix, fn in [
        ("GET", "", listing),
        ("GET", "/{i}", get),
        ("GET", "/{i}/versions", versions),
        ("POST", "", create),
        ("PATCH", "/{i}", patch),
        ("DELETE", "/{i}", delete),
    ]:
        api.add_api_route(
            path + suffix, fn, methods=[method], name=kind + "_" + fn.__name__
        )


for kind, cls in [
    ("profiles", Profile),
    ("providers", Provider),
    ("models", Model),
    ("policies", Policy),
]:
    register(kind, cls)
app.include_router(api)
web = Path("frontend/dist")
if (web / "assets").exists():
    app.mount("/assets", StaticFiles(directory=web / "assets"))

    @app.get("/{path:path}", include_in_schema=False)
    async def index(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "not_found")
        return FileResponse(web / "index.html")
