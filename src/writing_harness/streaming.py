"""Collect one Chat Completions choice without exposing unvalidated deltas."""

import asyncio
import json
import re

import httpx


class Stop(Exception):
    def __init__(self, code, delay=0, *, usage=None, phase=None):
        self.usage = usage
        self.phase = phase
        self.code = code
        self.delay = delay
        super().__init__(code)


def token_pair(obj):
    usage = obj.get("usage")
    if isinstance(usage, dict):
        pair = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if all(type(n) == int and n >= 0 for n in pair):
            return pair
    return None


async def frames(response):
    """Yield SSE data records. Some gateways ignore stream and return one JSON body."""
    buf = bytearray()
    lines = []
    total = 0
    mode = None
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > 4_000_000:
            raise ValueError("response size")
        buf.extend(chunk)
        if mode is None:
            if len(buf) < 3 or not buf.strip():
                continue
            if buf.startswith(b"\xef\xbb\xbf"):
                del buf[:3]
            mode = "json" if buf.lstrip().startswith(b"{") else "sse"
        if mode == "json":
            continue
        # Handle CRLF split across packets, including a split UTF-8 code point.
        start = 0
        for match in re.finditer(rb"\r\n|\n|\r(?!\Z)", buf):
            line = bytes(buf[start : match.start()])
            start = match.end()
            if not line:
                if lines:
                    yield b"\n".join(lines), True
                    lines.clear()
            elif line == b"data" or line.startswith(b"data:"):
                lines.append(line[5:].removeprefix(b" "))
        del buf[:start]
    if mode == "json":
        yield bytes(buf), False
    elif buf.strip() or lines:
        # Accept a final marker without its trailing blank line, never a partial delta.
        if (not lines and bytes(buf).strip() in (b"data: [DONE]", b"data:[DONE]")) or (
            not buf.strip() and lines == [b"[DONE]"]
        ):
            yield b"[DONE]", True
        else:
            raise ValueError("incomplete event")


async def completion(response, key, first_s, idle_s):
    parts = []
    tokens = None
    finished = False
    phase = "first_token"
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(first_s) as timer:
            async for data, streaming in frames(response):
                if not data.strip():
                    continue
                if data.strip() == b"[DONE]":
                    break
                obj = json.loads(data)
                if obj.get("error") is not None:
                    raise Stop("provider_error", usage=tokens)
                tokens = token_pair(obj) or tokens
                if not streaming:
                    parts.append(obj["choices"][0]["message"]["content"])
                    break
                # Usage can arrive after the stop chunk with an empty choices list.
                choices = obj.get("choices", [])
                if not choices:
                    continue
                choice = choices[0]
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content:
                    if finished or not isinstance(content, str):
                        raise ValueError
                    parts.append(content)
                reason = choice.get("finish_reason")
                if reason is not None:
                    if reason != "stop":
                        raise ValueError
                    finished = True
                # Reasoning is progress, never part of the generated JSON.
                if (
                    content
                    or delta.get("reasoning_content")
                    or delta.get("reasoning")
                    or reason
                ):
                    phase = "stream_idle"
                    timer.reschedule(loop.time() + idle_s)
            else:
                if not finished:
                    raise ValueError("stream ended without a terminal marker")
        raw = "".join(parts)
        if key in raw:
            raise ValueError
        return json.loads(raw), tokens
    except (TimeoutError, httpx.TimeoutException):
        raise Stop("timeout", usage=tokens, phase=phase) from None
    except httpx.HTTPError:
        raise Stop("transport", usage=tokens) from None
    except (
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
    ):
        raise Stop("invalid_response", usage=tokens) from None
