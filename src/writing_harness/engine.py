import asyncio
import re
import time
import uuid
from collections import Counter

from .evidence import Extraction, align
from .provider import Stop
from .scheduler import Scheduler
from .schemas import (
    Config,
    CoordinationPlan,
    Draft,
    Evaluation,
    ExpressionPlan,
    ModuleTask,
    RunRequest,
    RunResult,
    defaults,
)


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def parse_units(ir, sources, mode):
    units = {u.unit_id: u for u in ir.units}
    require(len(units) == len(ir.units), "duplicate_unit")
    seen = set()
    for u in units.values():
        quotes = []
        for r in u.evidence_refs:
            require(
                r.source_id in sources and r.start < r.end <= len(sources[r.source_id]),
                "invalid_evidence",
            )
            quotes.append(sources[r.source_id][r.start : r.end])
            seen.add(r.source_id)
        require(
            all(any(x in q for q in quotes) for x in u.protected_literals),
            "unsupported_literal",
        )
        if u.kind not in ("background", "rhetoric") or mode == "rewrite":
            u.required = True
    require(seen == set(sources), "missing_source")
    return units


def check_order(units, modules, order, allowed):
    require(len(order) == len(modules) and set(order) == set(modules), "invalid_order")
    ids = [i for m in order for i in modules[m].unit_ids]
    require(
        len(ids) == len(set(ids))
        and set(ids) <= units.keys()
        and units.keys() - set(ids) <= allowed,
        "invalid_coverage",
    )
    seen = set()
    for i in ids:
        require(set(units[i].dependencies) <= seen, "invalid_dependency")
        seen.add(i)


def numbers(text):
    return Counter(re.findall(r"\d+(?:\.\d+)*%?", re.sub(r"(?m)^\s*\d+、", "", text)))


def errors(text, units, ev, threshold, original, report=False):
    ids = {u.unit_id for u in units}
    problems = list(ev.errors)
    if not {u.unit_id for u in units if u.required} <= set(ev.covered) <= ids:
        problems.append("coverage")
    if min(ev.accuracy, ev.confidence) < threshold:
        problems.append("low_confidence")
    if any(l not in text for u in units if u.required for l in u.protected_literals):
        problems.append("literal")
    if (
        numbers(text) - numbers(original)
        or numbers(" ".join(u.proposition for u in units if u.required)).keys()
        - numbers(text).keys()
    ):
        problems.append("number")
    # Conservative polarity check complements the semantic evaluator.
    negative = r"不支持|不能|不得|尚未|未能|不会|没有|并非|禁止|无法|不允许|不再"
    if any(
        re.search(negative, u.proposition) for u in units if u.required
    ) and not re.search(negative, text):
        problems.append("negation")
    if report and (
        not re.search(r"(?m)^\s*1、", text) or re.search("扫描完成|范围界定", text)
    ):
        problems.append("format")
    return problems


async def run(
    request: RunRequest,
    config: Config | None = None,
    *,
    observer=None,
    assets=None,
    adapters=None,
    pool=None,
    global_concurrency=16,
    run_id=None,
    strategy="E5",
) -> RunResult:
    cfg = (config or defaults()).model_copy(deep=True)
    policy = cfg.policies[request.routing_policy_id]
    profile = cfg.profiles[request.profile_id]
    types = {
        cfg.providers[cfg.models[i].provider].type
        for route in policy.routing.values()
        for i in route
    }
    require(len(types) == 1, "mixed_mock_live")
    rid = run_id or uuid.uuid4().hex
    started = time.monotonic()
    stage = ""

    def emit(event, **details):
        if observer:
            observer(
                event,
                dict(
                    stage=stage,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    **details,
                ),
            )

    def enter(value):
        nonlocal stage
        if stage:
            emit("stage.completed")
        stage = value
        if stage:
            emit("stage.started")

    rt = policy.runtime
    if strategy in ("C", "D", "E1", "E2"):
        name = policy.routing[
            "semantic_parse" if strategy != "E2" else "simple_generate"
        ][0]
        require(
            all(k in cfg.models[name].capabilities for k in policy.routing),
            "capability",
        )
        policy.routing = {k: [name] for k in policy.routing}
    if strategy == "C":
        rt.candidate_count = 1
    if strategy != "E5":
        rt.dynamic = False
    scheduler = Scheduler(cfg, policy, emit, adapters, pool, global_concurrency)
    ask = scheduler.ask
    store = {} if assets is None else assets
    sources = {s.source_id: s.text for s in request.sources}
    base = dict(mode=request.mode, intent=request.intent, profile=profile.model_dump())
    material = dict(base, sources=[s.model_dump() for s in request.sources])
    coverage = []
    text = None

    def finish(status, issues):
        return RunResult(
            run_id=rid,
            status=status,
            issues=issues,
            coverage=coverage,
            text=text,
            usage=scheduler.usage(),
            trace_ref=rid,
        )

    async def generate(m, repair=""):
        us = [units[i] for i in m.unit_ids]
        quotes = [
            sources[r.source_id][r.start : r.end] for u in us for r in u.evidence_refs
        ]
        complex_task = (
            repair
            or m.complexity == "complex"
            or len({r.source_id for u in us for r in u.evidence_refs}) > 1
            or any(
                u.dependencies
                or u.kind in ("opinion", "rhetoric", "inference")
                or re.search("除非|仅当|但|不得", u.proposition)
                for u in us
            )
        )
        op = (
            "complex_generate"
            if complex_task and strategy != "E3"
            else "simple_generate"
        )
        mid = m.module_id
        payload = dict(
            base,
            units=[u.model_dump() for u in us],
            evidence=quotes,
            module=m.model_dump(),
            context=plan.global_context,
            repair=repair,
        )
        emit("module.started", module_id=mid, operation=op)
        candidates = store.setdefault("candidates", {}).setdefault(mid, [])
        best = None
        failures = []
        for i in range(
            rt.max_attempts_per_module if rt.dynamic else rt.candidate_count
        ):
            idx = max(0, i - rt.candidate_count + 1) if rt.dynamic else 0
            if idx:
                emit("route.escalated", module_id=mid, reason=failures, route_index=idx)
            try:
                draft, name = await ask(
                    op,
                    Draft,
                    dict(payload, variant=i + 1, previous_errors=failures),
                    idx,
                    mid,
                    False,
                )
            except Stop as e:
                if (
                    e.code
                    not in (
                        "invalid_response",
                        "timeout",
                        "transport",
                        "rate_limit",
                        "provider_error",
                    )
                    or e.delay > rt.timeout_s
                ):
                    raise
                failures = [e.code]
                if i + 1 < rt.max_attempts_per_module:
                    await asyncio.sleep(max(0.1, e.delay))
                if best and i + 1 >= rt.candidate_count:
                    break
                continue
            ev, _ = await ask(
                "semantic_evaluate",
                Evaluation,
                dict(payload, candidate=draft.text),
                int(bool(complex_task)),
                mid,
            )
            failures = errors(draft.text, us, ev, rt.threshold, "\n".join(quotes))
            score = round(
                0.35 * ev.accuracy
                + 0.25 * ev.naturalness
                + 0.25 * ev.style
                + 0.15 * ev.brevity,
                4,
            )
            cid = f"{mid}-{len(candidates) + 1}"
            candidates.append(
                dict(
                    candidate_id=cid,
                    model_id=name,
                    text=draft.text,
                    issues=failures,
                    score=score,
                    covered=ev.covered,
                )
            )
            emit(
                "candidate.evaluated",
                module_id=mid,
                model_id=name,
                candidate_id=cid,
                score=score,
                issues=failures,
            )
            if not failures and (not best or score > best[0]):
                best = (score, draft.text, cid)
            if best and i + 1 >= rt.candidate_count:
                break
        if not best:
            raise Stop(failures[0] if failures else "quality")
        emit("module.completed", module_id=mid, candidate_id=best[2])
        return best[1]

    try:
        enter("received")
        if strategy in ("A", "B"):
            out, _ = await ask(
                "simple_generate",
                Draft,
                dict(
                    material,
                    instruction="直接写作"
                    if strategy == "A"
                    else "用自然口语润色，避免模板、空话、强行总结，保留事实。",
                ),
            )
            text = out.text
            enter("final_check")
            ev, _ = await ask("final_check", Evaluation, dict(material, candidate=text))
            issues = errors(text, [], ev, rt.threshold, "\n".join(sources.values()))
            enter("")
            return finish("needs_review" if issues or not text else "succeeded", issues)
        enter("parsed")
        extraction, _ = await ask("semantic_parse", Extraction, material)
        for attempt in range(2):
            problems = []
            try:
                ir = align(extraction, sources, problems)
                break
            except Stop as exc:
                # Quoted text stays in expiring assets, never in the event log.
                store.setdefault("evidence_checks", []).append(problems[:10])
                emit(
                    "evidence.checked",
                    reason=exc.code,
                    count=len(problems),
                    retrying=not attempt,
                )
                if attempt:
                    raise
                feedback = dict(
                    material,
                    correction={
                        "instruction": "重新从原始资料提取完整语义。下列引用未能核对，请纠正对应引句和原词。逐字引用，保持事实、实体、数字和否定，不得杜撰或为通过检查而省略必保内容。",
                        "issues": problems[:10],
                    },
                )
                extraction, _ = await ask(
                    "semantic_parse", Extraction, feedback, retry=False
                )
        units = parse_units(ir, sources, request.mode)
        store["ir"] = ir.model_dump()
        enter("planned")
        plan, _ = await ask(
            "expression_plan", ExpressionPlan, dict(base, **store["ir"])
        )
        store["plan"] = plan.model_dump()
        modules = {m.module_id: m for m in plan.modules}
        order = plan.ordering.copy()
        allowed = set(plan.allowed_omissions)
        require(
            len(modules) == len(plan.modules)
            and allowed <= {i for i, u in units.items() if not u.required},
            "unauthorized_omission",
        )
        check_order(units, modules, order, allowed)
        enter("generating")
        tasks = [asyncio.create_task(generate(modules[k])) for k in order]
        try:
            parts = dict(zip(order, await asyncio.gather(*tasks)))
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        enter("validating")
        require(any(t.strip() for t in parts.values()), "empty")
        enter("coordinating")
        changes, _ = await ask(
            "global_coordinate",
            CoordinationPlan,
            dict(base, plan=store["plan"], parts=parts),
        )
        store["coordination"] = changes.model_dump()
        enter("composing")
        for change in changes.operations:
            keys = change.targets
            require(
                len(set(keys)) == len(keys) and set(keys) <= modules.keys(),
                "invalid_target",
            )
            ids = [i for k in keys for i in modules[k].unit_ids]
            first = keys[0]
            match change.action:
                case "reorder":
                    order = keys.copy()
                case "drop_optional":
                    require(set(ids) <= allowed, "unauthorized_omission")
                    for k in keys:
                        order.remove(k)
                        del modules[k]
                case "merge_request" | "rewrite_transition":
                    if change.action == "merge_request":
                        require(
                            len(keys) == 2
                            and order.index(keys[1]) == order.index(first) + 1,
                            "invalid_merge",
                        )
                        order.remove(keys[1])
                        del modules[keys[1]]
                    else:
                        require(
                            len(keys) == 1
                            and all(units[i].kind == "rhetoric" for i in ids),
                            "invalid_transition",
                        )
                    modules[first] = ModuleTask(
                        module_id=first,
                        unit_ids=ids,
                        goal=change.action,
                        context="\n".join(parts[k] for k in keys),
                        constraints=[],
                        complexity="complex",
                    )
                    parts[first] = await generate(modules[first], change.action)
            check_order(units, modules, order, allowed)
            emit("coordination.applied", action=change.action, targets=keys)
        text = "\n\n".join(parts[k].strip() for k in order if parts[k].strip())
        require(bool(text), "empty")
        enter("final_check")
        ev, _ = await ask(
            "final_check",
            Evaluation,
            dict(material, units=store["ir"]["units"], candidate=text),
        )
        coverage = ev.covered
        issues = errors(
            text,
            list(units.values()),
            ev,
            rt.threshold,
            "\n".join(sources.values()),
            request.profile_id == "report",
        )
        enter("")
        return finish("needs_review" if issues else "succeeded", issues)
    except asyncio.CancelledError:
        return finish("cancelled", [])
    except Stop as e:
        return finish(
            "failed"
            if e.code
            in (
                "authentication",
                "unsafe_endpoint",
                "missing_key",
                "request_rejected",
                "transport",
                "provider_error",
                "timeout",
                "rate_limit",
                "no_route",
            )
            else "needs_review",
            [e.code],
        )
