import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from writing_harness import defaults
from writing_harness.scheduler import Scheduler
from writing_harness.schemas import Draft
from writing_harness.streaming import Stop, completion


def event(**payload):
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\r\n\r\n").encode()


def delta(content=None, finish=None, **extra):
    return event(
        choices=[
            dict(index=0, delta=dict(content=content, **extra), finish_reason=finish)
        ]
    )


done = b"data: [DONE]\r\n\r\n"
usage = event(choices=[], usage=dict(prompt_tokens=40, completion_tokens=7))


class Stream(httpx.AsyncByteStream):
    def __init__(self, items):
        self.items = items

    async def __aiter__(self):
        for item in self.items:
            if isinstance(item, float):
                await asyncio.sleep(item)
            else:
                yield item


def read(items):
    return asyncio.run(
        completion(httpx.Response(200, stream=Stream(items)), "fake_key", 0.1, 0.1)
    )


def test_utf8_and_crlf_split_at_every_byte():
    data = (
        b"\xef\xbb\xbf: ping\r\n\r\n"
        + delta(role="assistant")
        + delta(reasoning_content="内部")
        + delta('{"text":"南')
        + delta('京"}')
        + delta(finish="stop")
        + usage
        + done
    )
    assert read(bytes([c]) for c in data) == ({"text": "南京"}, (40, 7))


def test_stop_and_eof_without_usage():
    assert read([delta("{}") + delta(finish="stop")]) == ({}, None)


@pytest.mark.parametrize(
    "chunks,code",
    [
        ([delta("{}")], "invalid_response"),
        ([delta("{}"), delta(finish="length"), done], "invalid_response"),
        ([delta("{"), done], "invalid_response"),
        ([delta("{}"), event(error={"message": "fake_key"})], "provider_error"),
        ([delta('{"k":"fake_'), delta('key"}'), done], "invalid_response"),
        ([b"data: bad\n\n"], "invalid_response"),
        ([b"x" * 4000001], "invalid_response"),
    ],
)
def test_reject_partial_or_invalid(chunks, code):
    with pytest.raises(Stop) as e:
        read(chunks)
    assert e.value.code == code and "fake_key" not in str(e.value)


def test_invalid_json_keeps_usage():
    with pytest.raises(Stop) as e:
        read([delta("bad"), usage, done])
    assert e.value.usage == (40, 7)


@pytest.mark.parametrize(
    "prefix,phase", [([], "first_token"), ([delta("{")], "stream_idle")]
)
def test_heartbeats_do_not_extend_wait(prefix, phase):
    with pytest.raises(Stop) as e:
        read(prefix + [0.04, b": ping\n\n"] * 5)
    assert e.value.code == "timeout" and e.value.phase == phase


def test_cancel():
    async def check():
        task = asyncio.create_task(
            completion(
                httpx.Response(200, stream=Stream([delta("{"), 10.0])), "fake_key", 1, 1
            )
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())


def test_slow_openai_stream_survives_old_deadline(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Accept"), data))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for part in [
                delta('{"text":'),
                delta('"中文",'),
                delta('"covered_unit_ids":[]}'),
            ]:
                self.wfile.write(part)
                self.wfile.flush()
                time.sleep(0.4)
            self.wfile.write(delta(finish="stop") + usage + done)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1"
            monkeypatch.setenv("WH_LOCAL_ENDPOINTS", url)
            monkeypatch.setenv("WH_KEY_LOCAL", "fake_key")
            cfg = defaults()
            provider = cfg.providers["offline"]
            provider.type = "openai_compatible"
            provider.base_url = url
            provider.credential_ref = "env:WH_KEY_LOCAL"
            policy = cfg.policies["balanced"]
            policy.runtime.timeout_s = 1
            policy.runtime.total_timeout_s = 5
            events = []
            s = Scheduler(cfg, policy, lambda kind, **d: events.append(d))
            out, _ = asyncio.run(s.ask("simple_generate", Draft, {}, retry=False))
            assert out.text == "中文"
            assert s.usage()["tokens"] == 47
            assert len(seen) == 1
            path, accept, body = seen[0]
            assert path == "/v1/chat/completions" and accept == "text/event-stream"
            assert body["stream"] is True and body["stream_options"] == {
                "include_usage": True
            }
            assert events[0]["latency_ms"] > 1000
        finally:
            server.shutdown()


def test_total_timeout_is_reported():
    class Endless:
        async def generate(self, request):
            await asyncio.sleep(5)

    cfg = defaults()
    cfg.providers["offline"].type = "openai_compatible"
    policy = cfg.policies["balanced"]
    policy.runtime.total_timeout_s = 1
    events = []
    scheduler = Scheduler(
        cfg,
        policy,
        lambda kind, **data: events.append(data),
        {"openai_compatible": Endless()},
    )
    with pytest.raises(Stop) as exc:
        asyncio.run(scheduler.ask("simple_generate", Draft, {}, retry=False))
    assert exc.value.code == "timeout"
    assert events[0]["timeout_phase"] == "total"
