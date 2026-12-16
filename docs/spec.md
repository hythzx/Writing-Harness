# Writing Harness 技术规格（SPEC）

版本：v0.1 | 日期：2026-12-16 | 状态：拟实施规格，未实现
关联：[PRD](requirements.md) · [治理方案](governance.md)

## 1. 架构决策

独立 Python 运行时直接访问 LLM API，不调用第三方 Agent Harness，不复用外部智能体会话或认证。模型、供应商、路由与执行逻辑解耦。建议 Python 3.11+、Pydantic 2、httpx、PyYAML、pytest；首期使用本地文件记录，SQLite 可在并发持久化需求明确后引入。所有选型为拟定规格，未固定依赖版本。

    CLI / Python SDK
          |
    Workflow Engine ---- Policy Registry
          |
    Parser -> Planner -> Module Generator -> Validator/Ranker
          |                    |                     |
          +------------- Inference Scheduler --------+
                               |
                       Provider Adapter
                               |
                   Direct LLM API endpoints
          |
    Global Coordinator -> Composer -> Final Validator
          |
    Run Report / Feedback / Benchmark

Python 是唯一工作流控制者；模型仅提供受限结构化响应。模型不得决定跳过阶段、调用工具或变更预算。

## 2. 模块和目录

    src/writing_harness/
      core/{parser,planner,generator,analyzer,scorer,coordinator,composer}.py
      inference/{protocol,registry,provider,scheduler,budget}.py
      runtime/{engine,state,storage}.py
      schemas/
      profiles/
      cli.py
    policies/{news,technical,report}.yaml
    examples/config.example.yaml
    benchmarks/{datasets,baselines,evaluators}/
    tests/{unit,integration,regression}/

模块以接口依赖而不是具体供应商耦合。测试可注入 MockProvider、时钟及价格表。

## 3. 数据契约

所有内部对象具有 schema_version；模型响应通过 JSON Schema/Pydantic 严格校验，额外字段默认拒绝。标识为运行内唯一字符串，字符范围为 Unicode code point 半开区间。

| 对象 | 必需字段及语义 |
| --- | --- |
| RunRequest | mode(generate/rewrite), sources[], profile_id, intent, config_version, budget |
| Source | source_id, text, origin, optional metadata；原始内容不可变 |
| SemanticUnit | unit_id, kind(reported_fact/opinion/inference/background/rhetoric), proposition, evidence_refs[], required, certainty, protected_literals[], dependencies[] |
| EvidenceRef | source_id, start, end；范围合法且引用可追溯 |
| ExpressionPlan | modules[], ordering, global_context, allowed_omissions[] |
| ModuleTask | module_id, unit_ids[], goal, context, constraints, complexity, candidate_count |
| Candidate | candidate_id, module_id, text, covered_unit_ids[], model_id, attempt_id |
| ValidationIssue | issue_id, unit_ids[], span, type, severity, reason, action |
| CoordinationPlan | operations[]；只能作用于已有模块或明确授权的过渡句 |
| RunResult | run_id, status, text 或 null, coverage, issues[], usage, trace_ref |

必保语义不可省略；reported_fact 表示来源中的陈述，不表示外部核实。rewrite 默认保留作者观点和推测属性；generate 不得将来源未包含的推论作为事实。候选自报覆盖仅为线索，必须独立校验。

## 4. 工作流与状态机

    received -> parsed -> planned -> generating -> validating
      -> coordinating -> composing -> final_check -> succeeded
                                      `-> needs_review / failed / cancelled

每个阶段保存版本化状态和输入输出摘要。模块任务可以并行，最终排序依据计划而非完成时间。失败重试不改变已完成模块；首期不承诺跨进程恢复，若中断则报告不完整运行，后续版本再实现 checkpoint resume。

阶段契约：
1. Parser：强模型提取 IR；Python 校验来源、引用范围及必要实体。
2. Planner：强模型生成模块图；Python 检查覆盖、循环依赖及省略授权。
3. Generator：按任务复杂度路由，生成 K 个候选；默认 K=2，可配置。
4. Validator：L0 检查结构、格式、保护字面量；语义评估模型检查命题、否定、归属、限定语和新增内容。
5. Ranker：硬性约束优先，其余候选按自然度、文体、冗余排序；低置信度触发升级或复核。
6. Coordinator：强模型读取全文及计划，返回受限操作，不默认生成全文。
7. Composer：Python 执行排序、授权删除、拼接、标点规范；合并或过渡重写作为新局部任务执行并复核。
8. Final Validator：重新检查必保语义、全文一致性、无依据新增、格式；失败进入有限局部修复或 needs_review。

## 5. 推理适配协议

    class InferenceProvider(Protocol):
        async def generate(self, request: InferenceRequest) -> InferenceResponse: ...

InferenceRequest: request_id, run_id, task_id, operation, model_id, messages, response_schema, max_output_tokens, timeout_s, temperature(optional).
InferenceResponse: status, structured_output, provider_request_id(optional), resolved_model, usage(input/output tokens or unknown), latency_ms, error(optional).

首期实现 OpenAI-compatible HTTP adapter 与 MockProvider；其他原生 API adapter 按需要加入。不同 API 的 structured output 能力由配置声明并经测试，不支持时使用 JSON 文本解析加严格校验，不能宣称服务端强制 schema。网络错误分为 authentication、rate_limit、timeout、transport、invalid_response、provider_error、budget_exhausted。鉴权错误不盲目重试；429 遵循可用 Retry-After 并受截止时间约束；请求超时可能已计费。

## 6. 异构推理调度

### 6.1 能力级别与注册

L0：Python 确定性计算；L1：轻量模型；L2：通用模型；L3：高性能模型。级别是逻辑角色，不等价于参数规模或品牌。

ModelDescriptor: id, provider_id, upstream_model, tier, capabilities[], context_limit, max_output_tokens, structured_output, pricing(optional), concurrency_limit, enabled.
CapabilityRegistry 记录中文表达、事实抽取、语义评估、结构化输出等专项实测值及评测版本。未测模型标记 unknown，不凭营销信息赋分。

### 6.2 任务分级与路由

默认解析、规划、全局协调为 L3；简单局部生成 L1；涉及多来源、观点冲突、复杂限定、修辞或跨模块依赖则 L2/L3；评估按风险选择独立模型。复杂度由规则与规划元数据共同确定，不能仅依据字数。

路由过程：
1. 筛选满足能力、上下文、数据权限和可用性约束的模型。
2. 按操作类型、复杂度、质量历史及预算选择起始模型；静态配置优先，动态策略可关闭。
3. 原子预留预算与并发额度，调用模型。
4. 执行硬约束和语义质量检查。
5. 可修复错误允许一次同级重试；重复质量失败升级至下一级可用模型；每任务最多 3 次生成调用（示例默认值），评价调用单独受全局预算约束。
6. 高级模型仍失败、无可用路由或预算耗尽时返回 needs_review/failed，记录原因。

升级针对失败模块，不重跑成功模块。不得为了省钱自动降级必需的高风险评估。传输故障与质量失败分别统计；故障切换不得绕过数据权限。避免候选生成模型成为唯一评估者，高风险问题可使用独立强模型或人工。

### 6.3 配置示例

以下 endpoint、模型均为占位配置，非实际服务推荐。

    schema_version: "0.1"
    providers:
      primary:
        type: openai_compatible
        base_url_env: WH_PRIMARY_URL
        api_key_env: WH_PRIMARY_KEY
      secondary:
        type: openai_compatible
        base_url_env: WH_SECONDARY_URL
        api_key_env: WH_SECONDARY_KEY
    models:
      light:
        provider: primary
        model: MODEL_LIGHT
        tier: L1
      standard:
        provider: primary
        model: MODEL_STANDARD
        tier: L2
      strong:
        provider: secondary
        model: MODEL_STRONG
        tier: L3
    routing:
      semantic_parse: [strong]
      expression_plan: [strong]
      simple_generate: [light, standard, strong]
      complex_generate: [standard, strong]
      semantic_evaluate: [standard, strong]
      global_coordinate: [strong]
    runtime:
      max_concurrency: 4
      max_attempts_per_module: 3
      candidate_count: 2
      max_repair_rounds: 2
      timeout_s: 60
    budget:
      max_calls: 100
      max_total_tokens: 100000
      max_estimated_cost_usd: 1.0

配置启动时校验引用、能力、价格、阈值及预算。示例预算非推荐值；真实运行需明确价格或使用仅 token/调用预算的配置。费用硬上限启用时，未知价格模型不得进入该路由。

## 7. 预算与并发

预算由 Python 统一维护，包含所有生成、评价、修复、重试调用。派发前按输入估算及最大输出预留 token/费用，原子扣减可用额度；完成后按供应商 usage 结算，未知用量按保守预留值记录。供应商计费、隐藏推理 token、超时及估算误差可能使账单高于预估；报告区分估算与实际可获取用量，不承诺绝对账单上限。超时取消尽力而为，远端可能继续执行。每模型和全局并发均有限制。

## 8. 质量门禁与整合

硬门禁：合法 schema、必保语义覆盖、无明显实体/数字/否定错误、无未经授权的新增命题、无未解决严重问题。语义判断存在不确定性，疑难结果进入人工复核而非声称程序已证明真实。

软评分初始权重：语义准确 0.35、自然度 0.25、文体/偏好 0.25、简洁 0.15；冗余等扣分，分数归一化；参数需开发集校准。语义准确低于门槛不可由其他分数抵消。可选语义允许空候选。

协调操作白名单：reorder、drop_optional、merge_request、rewrite_transition、keep。删除必须引用允许省略的语义；merge_request 和 rewrite_transition 必须有目标范围、必保单元和来源。Python 不直接拼接成语法错误的句子，而是对需要语言生成的合并请求发起局部模型调用。禁止无约束的全文 rewrite。首期全局检查采用强模型加确定性规则；超出上下文限制时分层检查或明确失败，不静默截断。

## 9. 文体策略

news：事实、具体功能、来源归属优先，避免无数据趋势、重复总结；technical：术语、版本、约束、逻辑关系优先；report：按项目及编号输出开发事项，禁止扫描过程旁白，不添加未证实进度。个人随笔及小说后续采用更大语义模块和作者意图保护策略。禁词仅作风险信号，不作一律删除依据。

## 10. CLI 与 SDK

    writing-harness generate --input material.json --profile news --config config.yaml --output result.md --report run.json
    writing-harness rewrite --input draft.md --profile technical --config config.yaml --output result.md --report run.json
    writing-harness benchmark --dataset dataset.jsonl --config config.yaml --strategy heterogeneous
    writing-harness validate-config --config config.yaml

支持 - 表示 stdin/stdout；诊断输出 stderr，正文不混入状态日志。退出码：0 succeeded、2 invalid_input/config、3 needs_review、4 failed、130 cancelled。输出文件原子替换，默认不覆盖输入文件，失败结果不得替换已存在成功正文。SDK 暴露 async run(request) -> RunResult，CLI 复用 SDK。HTTP API、Skill 客户端后续定义，不作为首期依赖。

## 11. 运行记录与安全

运行报告记录 run_id、版本、阶段状态、路由及升级原因、模型、调用数、token、价格版本、费用估算、耗时、覆盖及问题。默认仅保留元数据；正文、候选、语料需显式启用本地保存，设置保留期限及删除方式。环境变量或 Infisical 等外部密钥工具注入 API 凭证，不保存明文密钥、不回显、不上传 Git。配置只保存引用。API endpoint 由可信配置提供，原始资料不能改变 endpoint 或发送目标；默认仅允许 HTTPS，显式配置可信本地 HTTP 例外。输入作为数据隔离，模型不拥有工具权限。不同供应商的数据传输须经用户配置授权。

## 12. 测试与评测规格

单测：IR schema、来源范围、计划覆盖、路由、预算并发预留、升级、取消、操作白名单、输出原子性、密钥脱敏。
集成：MockProvider 模拟正常/429/超时/非法 JSON/低质量/鉴权失败；真实 API 用显式 opt-in，默认 CI 无网络无密钥。
回归：Firmkit/Homelo 示例、否定数字、引述观点、日期、跨模块指代、已有自然文本、输入提示注入、超长文本、预算耗尽。
对照：A 直接生成，B Humanizer，C 模块单候选，D 模块多候选；E1 全强模型，E2 全轻量，E3 固定异构，E4 复杂度路由，E5 质量驱动升级。控制模型、输入、文体、数据划分；同时报告等预算与实际预算结果。以人工盲评、语义错误、修改量、成本及延迟评价，模型评分仅辅助。门槛参考 PRD，基线测量后冻结。

## 13. 实施顺序与完成定义

1. schema、配置、MockProvider、状态机及测试。
2. 直接 API adapter、预算管理、模型注册与静态路由。
3. Parser/Planner、模块生成、硬校验、评分与动态升级。
4. 全局协调、Python 合并、最终检查、CLI/报告。
5. 三种文体策略、评测框架、离线 CI、真实模型实验。

各阶段须有测试及运行证据方可标记完成。首期不实现第三方 Harness 适配器、Web UI、通用 Agent 或自动训练。具体模型选择、价格、评分阈值、样本规模和性能目标仍需实测确认。
