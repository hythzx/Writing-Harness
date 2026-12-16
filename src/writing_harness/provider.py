import asyncio
import ipaddress
import json
import os
import socket
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from .schemas import Model, Provider


class Stop(Exception):
    def __init__(self, code, delay=0, *, usage=None):
        self.usage = usage
        self.code = code
        self.delay = delay
        super().__init__(code)


@dataclass
class InferenceRequest:
    operation: str
    model: Model
    provider: Provider
    messages: list
    schema: dict
    data: dict
    timeout_s: int


class InferenceProvider(Protocol):
    async def generate(
        self, r: InferenceRequest
    ) -> tuple[dict, tuple[int, int] | None]: ...


async def endpoint(base):
    u = urlsplit(base)
    local = base.rstrip("/") in os.getenv("WH_LOCAL_ENDPOINTS", "").split(",")
    if u.scheme != "https" and not local:
        raise Stop("unsafe_endpoint")
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise Stop("unsafe_endpoint")
    try:
        records = await asyncio.get_running_loop().getaddrinfo(
            u.hostname,
            u.port or (443 if u.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except (OSError, ValueError):
        raise Stop("transport") from None
    for record in records:
        ip = ipaddress.ip_address(record[4][0])
        if (
            ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or (not ip.is_global and not local)
        ):
            raise Stop("unsafe_endpoint")
    return str(
        httpx.URL(base.rstrip("/") + "/chat/completions").copy_with(
            host=records[0][4][0]
        )
    ), u


class OpenAIProvider:
    async def generate(self, r):
        key = os.getenv(r.provider.credential_ref[4:])
        if not key:
            raise Stop("missing_key")
        url, u = await endpoint(r.provider.base_url)
        body = dict(
            model=r.model.model,
            messages=r.messages,
            max_tokens=r.model.max_output_tokens,
        )
        if r.model.structured_output:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": r.schema},
            }
        try:
            async with httpx.AsyncClient(
                timeout=r.timeout_s, trust_env=False, follow_redirects=False
            ) as client:
                async with client.stream(
                    "POST",
                    url,
                    json=body,
                    headers={"Authorization": "Bearer " + key, "Host": u.netloc},
                    extensions={"sni_hostname": u.hostname},
                ) as response:
                    if response.status_code in (401, 403):
                        raise Stop("authentication")
                    if response.status_code == 429:
                        delay = response.headers.get("Retry-After", "1")
                        if not delay.isdigit():
                            import time
                            from email.utils import parsedate_to_datetime

                            try:
                                delay = max(
                                    0,
                                    parsedate_to_datetime(delay).timestamp()
                                    - time.time(),
                                )
                            except (ValueError, TypeError):
                                delay = 1
                        raise Stop("rate_limit", float(delay))
                    if response.status_code >= 500:
                        raise Stop("provider_error")
                    if response.status_code != 200:
                        raise Stop("request_rejected")
                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > 4000000:
                            raise Stop("invalid_response")
                    obj = json.loads(buf)
                    usage = obj.get("usage")
                    tokens = None
                    if isinstance(usage, dict):
                        pair = (
                            usage.get("prompt_tokens"),
                            usage.get("completion_tokens"),
                        )
                        if all(type(t) == int and t >= 0 for t in pair):
                            tokens = pair
                    # The service may bill even malformed model output.
                    try:
                        raw = obj["choices"][0]["message"]["content"]
                        if not isinstance(raw, str) or key in raw:
                            raise ValueError
                        return json.loads(raw), tokens
                    except (KeyError, IndexError, TypeError, ValueError):
                        raise Stop("invalid_response", usage=tokens) from None
        except httpx.TimeoutException:
            raise Stop("timeout") from None
        except httpx.HTTPError:
            raise Stop("transport") from None
        except (KeyError, TypeError, IndexError, ValueError, AttributeError):
            raise Stop("invalid_response") from None


class MockProvider:
    async def generate(self, r):
        await asyncio.sleep(0.015)
        d = r.data
        units = d.get("units", [])
        ids = [u["unit_id"] for u in units]
        match r.operation:
            case "semantic_parse":
                out = dict(
                    units=[
                        dict(
                            unit_id=f"u{i}",
                            kind="reported_fact",
                            proposition=s["text"],
                            evidence_refs=[
                                dict(
                                    source_id=s["source_id"],
                                    start=0,
                                    end=len(s["text"]),
                                )
                            ],
                            required=True,
                            certainty="来源陈述",
                            protected_literals=[],
                            dependencies=[],
                        )
                        for i, s in enumerate(d["sources"])
                    ]
                )
            case "expression_plan":
                out = dict(
                    modules=[
                        dict(
                            module_id="m" + i,
                            unit_ids=[i],
                            goal="保留原文",
                            context="",
                            constraints=[],
                            complexity="simple",
                        )
                        for i in ids
                    ],
                    ordering=["m" + i for i in ids],
                    global_context="",
                    allowed_omissions=[],
                )
            case "global_coordinate":
                out = {"operations": []}
            case "semantic_evaluate" | "final_check":
                out = dict(
                    covered=ids,
                    errors=[],
                    accuracy=1.0,
                    naturalness=1.0,
                    style=1.0,
                    brevity=1.0,
                    confidence=1.0,
                )
            case _:
                out = dict(
                    text="\n\n".join(u["proposition"] for u in units)
                    or "\n".join(s["text"] for s in d.get("sources", [])),
                    covered_unit_ids=ids,
                )
        return out, None
