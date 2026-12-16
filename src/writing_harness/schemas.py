from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Text = Annotated[str, Field(min_length=1, max_length=100000)]
Score = Annotated[float, Field(ge=0, le=1)]
Money = Annotated[Decimal, Field(ge=0, le=1000000, decimal_places=9)]
OPS = (
    "semantic_parse",
    "expression_plan",
    "simple_generate",
    "complex_generate",
    "semantic_evaluate",
    "global_coordinate",
    "final_check",
)


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["0.1"] = "0.1"


class Source(Schema):
    model_config = ConfigDict(frozen=True)
    source_id: ID
    text: Text
    origin: str = "manual"
    metadata: dict[str, str] = {}


class Budget(Schema):
    max_calls: int = Field(100, ge=1, le=500)
    max_total_tokens: int = Field(100000, ge=1, le=2000000)
    max_estimated_cost_usd: Money | None = None


class RunRequest(Schema):
    mode: Literal["generate", "rewrite"]
    sources: list[Source] = Field(min_length=1, max_length=50)
    profile_id: ID = "news"
    routing_policy_id: ID = "balanced"
    intent: str = Field("", max_length=2000)
    retention: Literal["metadata_only", "retain_content"] = "metadata_only"
    config_version: str = "local"
    budget: Budget | None = None

    @model_validator(mode="after")
    def validate_sources(self):
        if (
            len({s.source_id for s in self.sources}) != len(self.sources)
            or any(not s.text.strip() for s in self.sources)
            or sum(len(s.text) for s in self.sources) > 100000
        ):
            raise ValueError("sources")
        return self


class Provider(Schema):
    name: Text
    type: Literal["mock", "openai_compatible"] = "mock"
    base_url: str = ""
    credential_ref: str = Field("", pattern=r"^(env:WH_KEY_[A-Z0-9_]+)?$")
    enabled: bool = True
    allow_data: bool = False
    concurrency_limit: int = Field(4, ge=1, le=16)

    @model_validator(mode="after")
    def endpoint(self):
        import re

        if self.base_url and not re.fullmatch(
            r"https?://[a-zA-Z0-9.-]+(:[0-9]{1,5})?(/[a-zA-Z0-9._/-]*)?", self.base_url
        ):
            raise ValueError("endpoint")
        if self.type != "mock" and not (self.base_url and self.credential_ref):
            raise ValueError("credentials")
        return self


class Model(Schema):
    provider: ID
    model: Text
    tier: Literal["L1", "L2", "L3"]
    capabilities: list[ID] = list(OPS)
    context_limit: int = Field(65536, ge=128)
    max_output_tokens: int = Field(2048, ge=16, le=65536)
    structured_output: bool = False
    concurrency_limit: int = Field(2, ge=1, le=16)
    enabled: bool = True
    input_per_million: Money | None = None
    output_per_million: Money | None = None
    price_version: str = "unknown"


class Profile(Schema):
    name: Text
    rules: Text
    language: Text = "简体中文"
    format: Text = "纯文本或 Markdown"


class Runtime(Schema):
    candidate_count: int = Field(2, ge=1, le=5)
    max_attempts_per_module: int = Field(3, ge=1, le=8)
    max_concurrency: int = Field(4, ge=1, le=16)
    timeout_s: int = Field(60, ge=1, le=180)
    threshold: Score = 0.85
    dynamic: bool = True


class Policy(Schema):
    name: Text
    routing: dict[str, list[ID]]
    runtime: Runtime = Runtime()
    budget: Budget = Budget()

    @model_validator(mode="after")
    def valid(self):
        if (
            set(self.routing) != set(OPS)
            or not all(self.routing.values())
            or self.runtime.candidate_count > self.runtime.max_attempts_per_module
        ):
            raise ValueError("routes")
        return self


class Config(Schema):
    providers: dict[ID, Provider]
    models: dict[ID, Model]
    profiles: dict[ID, Profile]
    policies: dict[ID, Policy]

    @model_validator(mode="after")
    def references(self):
        if any(m.provider not in self.providers for m in self.models.values()):
            raise ValueError("provider")
        for p in self.policies.values():
            for op, route in p.routing.items():
                if any(
                    i not in self.models or op not in self.models[i].capabilities
                    for i in route
                ):
                    raise ValueError("capability")
        return self


def defaults():
    routes = dict(
        zip(
            OPS,
            [
                ["strong"],
                ["strong"],
                ["light", "standard", "strong"],
                ["standard", "strong"],
                ["standard", "strong"],
                ["strong"],
                ["strong"],
            ],
        )
    )
    return Config(
        providers={"offline": Provider(name="离线模拟", allow_data=True)},
        models={
            k: Model(provider="offline", model=k, tier=t)
            for k, t in zip(["light", "standard", "strong"], ["L1", "L2", "L3"])
        },
        profiles={
            "news": Profile(
                name="新闻摘要",
                rules="保留来源归属和具体事实，删除重复总结，不推断趋势。",
            ),
            "technical": Profile(
                name="技术文档", rules="保留术语、版本、限制、逻辑关系和代码。"
            ),
            "report": Profile(
                name="工作日报",
                rules="仅列实际开发事项，不写扫描过程或虚构进度。",
                format="项目名独占一行，下接 1、2、等分行编号事项。",
            ),
        },
        policies={
            "balanced": Policy(name="均衡", routing=routes),
            "economy": Policy(
                name="经济", routing=routes, runtime=Runtime(candidate_count=1)
            ),
            "quality": Policy(
                name="高质量",
                routing={
                    **routes,
                    "simple_generate": ["strong"],
                    "complex_generate": ["strong"],
                    "semantic_evaluate": ["strong"],
                },
                runtime=Runtime(candidate_count=3),
            ),
        },
    )


class EvidenceRef(Schema):
    source_id: ID
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class SemanticUnit(Schema):
    unit_id: ID
    kind: Literal["reported_fact", "opinion", "inference", "background", "rhetoric"]
    proposition: Text
    evidence_refs: list[EvidenceRef] = Field(min_length=1)
    required: bool
    certainty: Text
    protected_literals: list[Text]
    dependencies: list[ID]


class IR(Schema):
    units: list[SemanticUnit] = Field(min_length=1, max_length=100)


class ModuleTask(Schema):
    module_id: ID
    unit_ids: list[ID] = Field(min_length=1)
    goal: Text
    context: str
    constraints: list[str]
    complexity: Literal["simple", "complex"]


class ExpressionPlan(Schema):
    modules: list[ModuleTask] = Field(min_length=1, max_length=100)
    ordering: list[ID]
    global_context: str
    allowed_omissions: list[ID]


class Draft(Schema):
    text: str = Field(max_length=100000)
    covered_unit_ids: list[ID]


class Evaluation(Schema):
    covered: list[ID]
    errors: list[
        Literal[
            "addition",
            "omission",
            "negation",
            "attribution",
            "qualification",
            "contradiction",
            "format",
            "entity",
        ]
    ]
    accuracy: Score
    naturalness: Score
    style: Score
    brevity: Score
    confidence: Score


class Operation(Schema):
    action: Literal[
        "keep", "reorder", "drop_optional", "merge_request", "rewrite_transition"
    ]
    targets: list[ID] = Field(min_length=1)
    reason: Text


class CoordinationPlan(Schema):
    operations: list[Operation] = Field(max_length=20)


class RunResult(Schema):
    run_id: str
    status: Literal["succeeded", "needs_review", "failed", "cancelled"]
    text: str | None = None
    coverage: list[str] = []
    issues: list[str] = []
    usage: dict
    trace_ref: str
