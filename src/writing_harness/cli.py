import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import yaml

from .engine import run
from .provider import Stop
from .schemas import Config, RunRequest, defaults


def write(path, content):
    if path == "-":
        sys.stdout.write(content)
        return
    target = Path(path)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf8", dir=target.parent, delete=False
    ) as f:
        tmp = f.name
        f.write(content)
    try:
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read(path):
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf8")


async def execute(a):
    cfg = (
        Config.model_validate(yaml.safe_load(read(a.config)))
        if a.config
        else defaults()
    )
    if a.action == "validate-config":
        return 0
    if not a.live and any(
        p.type != "mock" and p.enabled for p in cfg.providers.values()
    ):
        raise ValueError("live")
    paths = [
        p
        for p in [a.dataset or a.input, a.config, a.output, a.report]
        if p and p != "-"
    ]
    if (
        len(set(Path(p).resolve() for p in paths)) != len(paths)
        or a.output == a.report == "-"
    ):
        raise ValueError("paths")
    if a.action == "benchmark":
        if not a.dataset:
            raise ValueError("dataset")
        strategies = list("ABCD") + ["E" + str(i) for i in range(1, 6)]
        selection = (
            strategies
            if a.strategy == "all"
            else ["E5" if a.strategy == "heterogeneous" else a.strategy]
        )
        reports = []
        code = 0
        for line in read(a.dataset).splitlines():
            if not line.strip():
                continue
            req = RunRequest.model_validate_json(line)
            for strategy in selection:
                events = []
                result = await run(
                    req,
                    cfg,
                    strategy=strategy,
                    observer=lambda kind, e: events.append((kind, e)),
                )
                reports.append(
                    json.dumps(
                        dict(
                            strategy=strategy,
                            elapsed_ms=events[-1][1]["elapsed_ms"],
                            escalations=sum(k == "route.escalated" for k, e in events),
                            **result.model_dump(),
                        ),
                        ensure_ascii=False,
                    )
                )
                code = max(code, exit_code(result))
        if not reports:
            raise ValueError("empty")
        write(a.output, "\n".join(reports) + "\n")
        return code
    raw = read(a.input)
    sources = [dict(text=raw, source_id="s1")]
    if a.input.endswith(".json"):
        data = json.loads(raw)
        sources = data["sources"] if isinstance(data, dict) else data
    req = RunRequest(
        mode=a.action,
        sources=sources,
        profile_id=a.profile,
        routing_policy_id=a.policy,
        intent=a.intent,
    )
    events = []
    result = await run(
        req, cfg, observer=lambda kind, e: events.append(dict(e, kind=kind))
    )
    if a.report:
        write(
            a.report,
            json.dumps(
                dict(**result.model_dump(exclude={"text"}), events=events),
                ensure_ascii=False,
                indent=2,
            ),
        )
    if result.status == "succeeded":
        write(a.output, result.text)
    else:
        print(result.status, *result.issues, file=sys.stderr)
    return exit_code(result)


def exit_code(result):
    return dict(succeeded=0, needs_review=3, failed=4, cancelled=130)[result.status]


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "action", choices=["generate", "rewrite", "benchmark", "validate-config"]
    )
    for k, d in dict(
        config=None,
        input="-",
        output="-",
        report=None,
        profile="news",
        policy="balanced",
        intent="",
        dataset=None,
    ).items():
        p.add_argument("--" + k, default=d)
    p.add_argument(
        "--strategy",
        choices=["all", "heterogeneous", *"ABCD", "E1", "E2", "E3", "E4", "E5"],
        default="heterogeneous",
    )
    p.add_argument("--live", action="store_true")
    try:
        return asyncio.run(execute(p.parse_args()))
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError, Stop):
        print("检查配置、输入、路径或 --live 授权", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
