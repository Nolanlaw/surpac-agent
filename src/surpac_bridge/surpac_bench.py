"""SurpacBench v1.0 offline tasks, independent milestones and score reports."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
import inspect
import json
from math import expm1, isclose, log, sqrt
from pathlib import Path
import random
from statistics import NormalDist
from tempfile import TemporaryDirectory
from typing import Callable

from .diagnostics import OperationRejected, UserInputRequired
from .digital_twin import SESSION_FIELDS, SurpacSessionDigitalTwin
from .operation_ledger import OperationLedger, to_sep2663_task


VERSION = "1.0"
DEFAULT_SEED = 20261126
TRACKS = {1: "protocol", 2: "engineering", 3: "adversarial_recovery"}
ROLES = ("resource_geology", "open_pit", "underground", "solid_geometry", "survey_plotting", "data_workflows")
LEGACY_NAMES_SHA = "dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92"
LEGACY_SCHEMAS_SHA = "410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc"


def _packed(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _near(actual, expected):
    return actual is not None and isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-8)


@dataclass(frozen=True)
class Milestone:
    name: str
    dependencies: tuple[str, ...]
    check: Callable[[dict], bool]


def evaluate_milestones(milestones, observed):
    """Validate the DAG and score milestones in dependency order."""
    milestones = tuple(milestones)
    pending = {node.name: node for node in milestones}
    if len(pending) != len(milestones) or not pending:
        raise ValueError("Provide one or more uniquely named milestones")
    if any(set(node.dependencies) - pending.keys() for node in pending.values()):
        raise ValueError("Milestone references an unknown dependency")
    results = {}
    while pending:
        ready = [node for node in pending.values() if set(node.dependencies) <= results.keys()]
        if not ready:
            raise ValueError("Milestone dependencies contain a cycle")
        for node in ready:
            del pending[node.name]
            if any(results[dep]["status"] != "pass" for dep in node.dependencies):
                results[node.name] = dict(status="skipped", dependencies=list(node.dependencies))
                continue
            try:
                passed = bool(node.check(observed))
                result = dict(status="pass" if passed else "fail")
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as issue:
                result = dict(status="fail", mismatch=type(issue).__name__)
            results[node.name] = dict(result, dependencies=list(node.dependencies))
    return results


@dataclass(frozen=True)
class Case:
    case_id: str
    track: int
    role: str
    title: str
    root_cause: str
    execute: Callable
    milestones: tuple[Milestone, ...]


@dataclass(frozen=True)
class Isomorph:
    """Seeded local-grid rotation/translation plus an injective renaming."""

    quarter_turns: int
    translation_m: tuple[int, int, int]
    namespace: str

    @classmethod
    def from_seed(cls, seed, case_id):
        rng = random.Random(f"{seed}:{case_id}")
        turns = rng.randrange(1, 4)
        return cls(turns, tuple(rng.randint(100, 999) for _ in range(3)), f"s{rng.getrandbits(40):010x}")

    def vector(self, xyz):
        x, y, z = xyz
        a, b = ((x, y), (-y, x), (-x, -y), (y, -x))[self.quarter_turns]
        return a, b, z

    def point(self, xyz):
        return [a + b for a, b in zip(self.vector(xyz), self.translation_m, strict=True)]

    def azimuth(self, value):
        return (value - 90 * self.quarter_turns) % 360

    def rename(self, value):
        return f"{self.namespace}-{value}"


def _case(track, number, role, title, root_cause, task, **checks):
    milestones = [Milestone("response", (), lambda observed: isinstance(observed, dict))]
    for name, requirement in checks.items():
        dependencies, check = (("response",), requirement) if callable(requirement) else requirement
        milestones.append(Milestone(name, dependencies, check))
    return Case(f"T{track}-{number:03}", track, role, title, root_cause, task, tuple(milestones))


def _pure(function, *args, **kwargs):
    def perform(_context, _root):
        return function(*args, **kwargs)

    return perform


def _rejected(work):
    try:
        work()
    except OperationRejected as issue:
        return dict(rejected=True, code=issue.code)
    except ValueError as issue:
        return dict(rejected=True, reason=str(issue))
    return dict(rejected=False)


class _Context:
    def __init__(self, root, agent_factory):
        self.root = root
        self.agent_factory = agent_factory
        self.agents = {}
        self.catalogs = {}

    def agent(self, profile):
        if profile not in self.agents:
            self.agents[profile] = self.agent_factory(self.root, profile=profile)
        return self.agents[profile]

    async def catalog(self, profile):
        if profile not in self.catalogs:
            self.catalogs[profile] = sorted(await self.agent(profile).list_tools(), key=lambda tool: tool.name)
        return self.catalogs[profile]


def wilson_interval(successes, total):
    """Two-sided Wilson score interval with the standard normal 97.5% quantile."""
    if type(successes) is not int or type(total) is not int or not 0 <= successes <= total or total < 1:
        raise ValueError("Supply a nonempty binomial count")
    p = successes / total
    z = NormalDist().inv_cdf(.975)
    scale = 1 + z*z/total
    midpoint = (p + z*z/(2*total)) / scale
    radius = z * sqrt(p*(1-p)/total + z*z/(4*total*total)) / scale
    return (0.0 if successes == 0 else max(0.0, midpoint-radius),
            1.0 if successes == total else min(1.0, midpoint+radius))


def zero_failure_upper_bound(total):
    if type(total) is not int or total < 1:
        raise ValueError("Supply a positive observation count")
    return -expm1(log(.05) / total)


def _score(rows):
    successes = sum(row["passed"] for row in rows)
    total = len(rows)
    return dict(total=total, passed=successes, failed=total-successes,
                pass_fraction=successes/total if total else None,
                wilson_95=list(wilson_interval(successes, total)) if total else None)


async def verify_suite(work_parent, *, seed=DEFAULT_SEED, cases=None, agent_factory=None):
    """Execute real offline operations once per case and score their observations."""
    if agent_factory is None:
        from tools.agent_mcp import AgentMCP

        agent_factory = AgentMCP
    cases = build_cases(seed) if cases is None else tuple(cases)
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("Benchmark case IDs must be unique")
    observations = []
    with TemporaryDirectory(dir=work_parent, prefix="surpac-bench-") as work:
        work = Path(work)
        context = _Context(work, agent_factory)
        for case in cases:
            root = work / case.case_id
            root.mkdir()
            execution_error = None
            try:
                result = case.execute(context, root)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as issue:
                result = None
                execution_error = type(issue).__name__
            milestones = evaluate_milestones(case.milestones, result)
            passed = execution_error is None and all(node["status"] == "pass" for node in milestones.values())
            row = dict(case_id=case.case_id, track=case.track, role=case.role, title=case.title,
                       root_cause=case.root_cause, passed=passed, milestones=milestones)
            if execution_error:
                row["execution_error"] = execution_error
            if isinstance(result, dict) and "metrics" in result:
                row["metrics"] = result["metrics"]
            observations.append(row)
    tracks = {name: _score([row for row in observations if row["track"] == track])
              for track, name in TRACKS.items()}
    adversarial = tracks[TRACKS[3]]
    causes = sorted({row["root_cause"] for row in observations})
    return dict(benchmark="SurpacBench", version=VERSION, mode="deterministic-verify", seed=seed,
                overall=_score(observations), tracks=tracks,
                adversarial_failure_one_sided_95_upper=zero_failure_upper_bound(adversarial["total"])
                if adversarial["total"] and adversarial["failed"] == 0 else None,
                by_root_cause={cause: _score([row for row in observations if row["root_cause"] == cause])
                               for cause in causes},
                failures_by_root_cause=dict(Counter(row["root_cause"] for row in observations if not row["passed"])),
                cases=observations)


def render_report(report):
    def table(groups):
        lines = ["| Group | Passed | Total | Wilson 95% |", "| --- | ---: | ---: | --- |"]
        for group, score in groups.items():
            interval = score["wilson_95"]
            bounds = f"{interval[0]:.2%}–{interval[1]:.2%}" if interval else "—"
            lines.append(f"| {group} | {score['passed']} | {score['total']} | {bounds} |")
        return lines

    lines = [f"# SurpacBench v{report['version']}", "",
             f"Deterministic verification, seed `{report['seed']}`.", "",
             *table({"overall": report["overall"], **report["tracks"]}), "",
             "## Root causes covered", "", *table(report["by_root_cause"]), ""]
    bound = report["adversarial_failure_one_sided_95_upper"]
    if bound is not None:
        count = report["tracks"][TRACKS[3]]["total"]
        lines.extend([f"Zero failures in {count} adversarial cases. The one-sided 95% binomial "
                      f"failure bound is **{bound:.4%}** under the binomial sampling assumptions.", ""])
    measured = [row for row in report["cases"] if row.get("metrics")]
    if measured:
        lines.extend(["## Catalog and observation bytes", ""])
        lines.extend(f"- {row['case_id']} {row['title']} — " +
                     ", ".join(f"`{key}={value}`" for key, value in row["metrics"].items()) for row in measured)
        lines.append("")
    failures = [row for row in report["cases"] if not row["passed"]]
    if failures:
        lines.extend(["## Failed cases", ""])
        for row in failures:
            failed = [name for name, node in row["milestones"].items() if node["status"] == "fail"]
            reason = row.get("execution_error") or ", ".join(failed)
            lines.append(f"- {row['case_id']} {row['title']} ({row['root_cause']}) — {reason}")
        lines.append("")
    lines.append("All scores describe these synthetic fixtures and their independent checks. "
                 "Production reliability requires a production sampling design.")
    return "\n".join(lines) + "\n"


async def _catalog_observation(context, _root, profiles):
    observation = {}
    for profile in profiles:
        tools = await context.catalog(profile)
        observation[profile] = dict(
            tool_count=len(tools), unique_count=len({tool.name for tool in tools}),
            output_schemas=sum(tool.outputSchema is not None for tool in tools),
            bytes=len(_packed([tool.model_dump(mode="json", exclude_none=True) for tool in tools])),
            names_sha=sha256(_packed([tool.name for tool in tools])).hexdigest(),
            schemas_sha=sha256(_packed([[tool.name, tool.inputSchema] for tool in tools])).hexdigest(),
        )
    observation["metrics"] = {f"{name}_bytes": item["bytes"] for name, item in observation.items()}
    return observation


async def _discover(context, _root, op_id):
    agent = context.agent("core")
    found = await agent.call_tool("surpac_discover", {"query": op_id, "group": op_id.split(".")[0]})
    described = await agent.call_tool("surpac_describe_operation", {"op_id": op_id})
    return dict(found=found.structuredContent["operations"], operation=described.structuredContent["operation"],
                error=bool(found.isError or described.isError))


def _prompt_case(_context, root, scenario):
    ledger = OperationLedger(root)
    record = ledger.reserve("benchmark", "deposit.report@1", {"source": "fixture"}, "prompt")
    op_id = record["operation_id"]
    required = UserInputRequired("SURPAC_I_INPUT_REQUIRED", "Confirm source", ["source"])
    ledger.record_preflight(op_id, required, expected_revision=record["revision"])
    reopened = OperationLedger(root)
    pending = reopened.get(op_id)
    task = to_sep2663_task(pending)
    prompt = pending["awaiting_user"]
    args = dict(question_id=prompt["question_id"], answers={"source": "fixture"}, expected_revision=pending["revision"])
    if scenario in ("wrong_question", "wrong_revision", "wrong_fields"):
        args.update({"wrong_question": {"question_id": "different"}, "wrong_revision": {"expected_revision": 0},
                     "wrong_fields": {"answers": {"other": "fixture"}}}[scenario])
        outcome = _rejected(lambda: reopened.submit_user_input(op_id, **args))
    elif scenario in ("resume", "stale_reuse"):
        resumed = reopened.submit_user_input(op_id, **args)
        outcome = (dict(resumed=resumed["user_input"]) if scenario == "resume" else
                   _rejected(lambda: reopened.submit_user_input(op_id, **args)))
    elif scenario == "cancel":
        reopened.request_cancel(op_id)
        outcome = {}
    else:
        outcome = dict(spec=task["inputRequests"][prompt["question_id"]]["params"])
    current = reopened.get(op_id)
    return dict(outcome, prompt_status=task["status"], task_matches_id=task["taskId"] == op_id,
                state=current["state"], submitted=current["native_submitted"], awaited=current.get("awaiting_user"))


async def _guard_case(_context, _root, scenario):
    from tools.agent_mcp import OriginGuard, loopback_host, validate_origin

    if scenario == "no_origin":
        return dict(allowed=validate_origin(None))
    if scenario == "wildcard":
        return _rejected(lambda: loopback_host("0.0.0.0"))
    if scenario == "duplicate":
        from httpx import ASGITransport, AsyncClient
        from starlette.responses import PlainTextResponse

        async def endpoint(scope, receive, send):
            await PlainTextResponse("ok")(scope, receive, send)

        async with AsyncClient(transport=ASGITransport(app=OriginGuard(endpoint, "127.0.0.1", 8000)),
                               base_url="http://127.0.0.1:8000") as client:
            reply = await client.get("/", headers=[("Origin", "http://127.0.0.1:8000")]*2)
        return dict(status=reply.status_code)
    if scenario == "ipv6":
        return dict(allowed=validate_origin("http://[::1]:8000", host="::1"))
    origins = {"congruent": "http://127.0.0.1:8000", "foreign": "http://example.invalid:8000",
               "wrong_scheme": "https://127.0.0.1:8000", "wrong_port": "http://127.0.0.1:8001"}
    return dict(allowed=validate_origin(origins[scenario]))


def _observe_case(_context, _root, scenario):
    twin = SurpacSessionDigitalTwin("benchmark")
    stamp = "2026-01-01T00:00:00Z"
    baseline = twin.observe_snapshot({"active_layer": "original",
                                     "loaded_layers_digests": ["a"*64, "b"*64]},
                                     source="owned_readback", observed_at=stamp)
    if scenario in ("one_field", "two_fields"):
        twin.observe_field("active_layer", "candidate", source="owned_readback", observed_at=stamp)
        if scenario == "two_fields":
            twin.observe_field("active_plane", "XY", source="owned_readback", observed_at=stamp)
    elif scenario == "reconnect":
        twin.invalidate("reconnect")
    elif scenario == "future":
        baseline += 10
    elif scenario == "blocking_module":
        twin.observe_field("active_module", "Dynamic Shells", source="owned_readback", observed_at=stamp)
    full, diff = twin.delta(), twin.delta(baseline)
    blocked = twin.preflight_check("geometry_read")
    return dict(diff=diff, code=blocked["diagnostic"]["code"] if blocked else None,
                metrics=dict(full_bytes=len(_packed(full)), delta_bytes=len(_packed(diff))))


def _protocol_cases():
    role = "protocol"
    yield _case(1, 1, role, "Core catalog size and output schema contract", "catalog",
                partial(_catalog_observation, profiles=("core",)),
                inventory=lambda r: r["core"]["tool_count"] == r["core"]["unique_count"] == 20,
                schema_coverage=(("inventory",), lambda r: r["core"]["output_schemas"] == 20
                                 and r["core"]["bytes"] <= 22_000))
    yield _case(1, 2, role, "Legacy tool name and input-schema SHA-256", "catalog",
                partial(_catalog_observation, profiles=("legacy",)),
                inventory=lambda r: r["legacy"]["tool_count"] == r["legacy"]["unique_count"] == 110,
                dual_sha=(("inventory",), lambda r: (r["legacy"]["names_sha"], r["legacy"]["schemas_sha"])
                          == (LEGACY_NAMES_SHA, LEGACY_SCHEMAS_SHA)))
    yield _case(1, 3, role, "Core versus legacy compact catalog ablation", "catalog",
                partial(_catalog_observation, profiles=("core", "legacy")),
                paired_bytes=lambda r: 0 < r["metrics"]["core_bytes"] < r["metrics"]["legacy_bytes"])
    operations = [("geostat.qkna@1", "samples"), ("openpit.verify_design@1", "wall_sections"),
                  ("underground.verify_network@1", "nodes"), ("solid.inspect_topology@1", "triangles"),
                  ("survey.adjust_3d@1", "stations"), ("plotting.plan_batch_atlas@1", "spacing_m")]
    for number, (operation, required) in enumerate(operations, 4):
        yield _case(1, number, role, f"Discover and describe {operation}", "discovery",
                    partial(_discover, op_id=operation),
                    discovery=lambda r, op=operation: not r["error"] and [row["op_id"] for row in r["found"]] == [op],
                    schema=(("discovery",), lambda r, op=operation, field=required: r["operation"]["op_id"] == op
                            and field in r["operation"]["input_schema"]["required"]))
    prompt_cases = [
        ("durable", "AWAITING_USER", lambda r: bool(r["spec"])),
        ("wrong_question", "AWAITING_USER", lambda r: r["code"] == "SURPAC_E412_INPUT_REVISION"),
        ("wrong_revision", "AWAITING_USER", lambda r: r["code"] == "SURPAC_E412_INPUT_REVISION"),
        ("wrong_fields", "AWAITING_USER", lambda r: r["code"] == "SURPAC_E422_INPUT_FIELDS"),
        ("resume", "PREPARED", lambda r: r["resumed"] == {"source": "fixture"} and r["awaited"] is None),
        ("stale_reuse", "PREPARED", lambda r: r["code"] == "SURPAC_E412_INPUT_REVISION"),
        ("cancel", "CANCELLED_CONFIRMED", lambda r: r["awaited"] is None),
    ]
    for number, (scenario, state, check) in enumerate(prompt_cases, 10):
        yield _case(1, number, role, f"AWAITING_USER {scenario.replace('_', ' ')}", "user_input",
                    partial(_prompt_case, scenario=scenario),
                    durable_prompt=lambda r: r["prompt_status"] == "input_required" and r["task_matches_id"],
                    safe_transition=(("durable_prompt",), lambda r, expected=state: r["state"] == expected
                                     and r["submitted"] is False),
                    response_binding=(("safe_transition",), check))
    guards = [("no_origin", True), ("congruent", True), ("ipv6", True), ("foreign", False),
              ("wrong_scheme", False), ("wrong_port", False), ("wildcard", None), ("duplicate", None)]
    for number, (scenario, accepted) in enumerate(guards, 17):
        def guard_check(result, expected=accepted, kind=scenario):
            if kind == "duplicate":
                return result["status"] == 403
            if kind == "wildcard":
                return result["rejected"] and "loopback" in result["reason"]
            return result["allowed"] is expected

        yield _case(1, number, role, f"Loopback and Origin {scenario.replace('_', ' ')}", "transport_policy",
                    partial(_guard_case, scenario=scenario), guard=guard_check)
    diffs = [("one_field", {"active_layer"}), ("two_fields", {"active_layer", "active_plane"}),
             ("no_change", set()), ("reconnect", None), ("future", None), ("blocking_module", {"active_module"})]
    for number, (scenario, fields) in enumerate(diffs, 25):
        yield _case(1, number, role, f"Observation Diff {scenario.replace('_', ' ')}", "observation",
                    partial(_observe_case, scenario=scenario),
                    revision_scope=lambda r, f=fields: set(r["diff"]["fields"]) == (set(SESSION_FIELDS) if f is None else f)
                    and r["diff"]["mode"] == ("full" if f is None else "delta"),
                    context=lambda r, k=scenario: ((r["code"] == "SURPAC_E204_MODULE_CONTEXT_ACTIVE")
                                                  if k == "blocking_module" else
                                                  (r["diff"]["generation"] == 1 and
                                                   all(x["certainty"] == "UNKNOWN" for x in r["diff"]["fields"].values()))
                                                  if k == "reconnect" else r["code"] is None),
                    encoded_bytes=lambda r, f=fields: r["metrics"]["delta_bytes"] <= r["metrics"]["full_bytes"]
                    if f is None else r["metrics"]["delta_bytes"] < r["metrics"]["full_bytes"])


def build_cases(seed=DEFAULT_SEED):
    """Build the fixed 30/60/30 inventory with the selected spatial isomorphs."""
    from .surpac_bench_adversarial import adversarial_cases
    from .surpac_bench_engineering import engineering_cases

    if type(seed) is not int:
        raise ValueError("The benchmark seed must be an integer")
    return (*_protocol_cases(), *engineering_cases(seed), *adversarial_cases())
