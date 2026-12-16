# Writing Harness 技术规格（SPEC）

版本：v0.2 | 日期：2026-12-16 | 状态：拟实施规格，未实现
关联：[PRD](requirements.md) · [治理方案](governance.md)

## 1. 架构决策

独立 Python 运行时直接访问 LLM API，不调用第三方 Agent Harness，不复用外部智能体会话或认证。模型、供应商、路由与执行逻辑解耦。建议 Python 3.11+、Pydantic 2、httpx、PyYAML、pytest；首期采用 Web 前后端分离、FastAPI、SQLite、SQLAlchemy、Alembic 与 SSE；CLI/SDK 保留独立运行能力。所有选型为拟定规格，未固定依赖版本。

    Vue Web UI -> REST API / SSE
                     |
    CLI / Python SDK + Application Service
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

    frontend/                 # Vue 3 + TypeScript + Vite
    backend/                  # FastAPI 应用服务、存储与迁移
    deploy/                   # Dockerfile 与 Compose 配置
    src/writing_harness/       # 无 Web/数据库依赖的核心包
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

支持 - 表示 stdin/stdout；诊断输出 stderr，正文不混入状态日志。退出码：0 succeeded、2 invalid_input/config、3 needs_review、4 failed、130 cancelled。输出文件原子替换，默认不覆盖输入文件，失败结果不得替换已存在成功正文。SDK 暴露 async run(request) -> RunResult，CLI 复用 SDK。HTTP API 为首期交付，与 CLI 共用核心引擎；Skill/MCP 客户端后续定义。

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
6. FastAPI 应用服务、SQLite 迁移、任务调度、SSE 与鉴权。
7. Vue 工作台、配置管理、任务详情、Compose 部署与端到端验收。

各阶段须有测试及运行证据方可标记完成。首期不实现第三方 Harness 适配器、通用 Agent 或自动训练。具体模型选择、价格、评分阈值、样本规模和性能目标仍需实测确认。


## 14. 独立系统技术架构

前端 Vue 3、TypeScript、Vite、Naive UI、Pinia、CodeMirror 6；图表按需引入 ECharts。后端 FastAPI、Pydantic、SQLAlchemy、Alembic、SQLite；Python asyncio 运行队列及模型请求。首期单用户、单后端进程、单实例部署，不引入 Redis/Celery。版本锁定在实际开发中完成。

前端只访问同源 /api/v1；不直接访问模型供应商，不持有 API Key。应用服务将持久化配置解析为不可变 RunRequest，调用 SDK；核心引擎通过注入 RunObserver、CancellationToken 和 StoragePort 输出进度，禁止依赖 FastAPI 或 ORM。CLI 可使用本地配置和文件存储独立运行。服务端为运行状态、预算和决策的唯一权威，浏览器断开不取消任务。

## 15. 前端页面及交互规范

| 路由 | 页面 | 首期要求 |
| --- | --- | --- |
| /workspace | 写作工作台 | 模式、文体、策略选择；原文、过程、结果三栏；取消、编辑副本、复制、下载 |
| /runs | 任务历史 | 分页、状态及日期筛选、重试为新任务、删除 |
| /runs/:id | 任务详情 | 阶段时间线、模块、模型、候选及质量问题（内容已保留时）、调用及费用统计 |
| /models | 模型管理 | 供应商与模型分别管理，配置表单、连接测试、启用及停用 |
| /routing | 调度策略 | 各阶段模型顺序、能力要求、升级、预算、并发配置 |
| /profiles | 文体管理 | 内置策略只读、复制、自定义版本、预览 |
| /settings | 系统设置 | 登录状态、数据保留、导出删除、部署信息 |
| /experiments | 实验中心 | v0.2 扩展；首期保留 CLI 实验能力 |
| /corpus | 个人语料 | v0.3 扩展 |

桌面左侧导航可折叠，三栏宽度可调整，过程栏可隐藏；窄屏使用标签切换或上下布局。输入/结果使用 Markdown 或纯文本编辑，不执行 HTML 脚本；提供可选安全预览。状态区显示阶段、完成模块数、耗时、调用次数、已知 token、估算费用及未知标志，不能凭空计算精确进度百分比。任何失败提供可理解的错误和下一步动作，不展示密钥或原始供应商报错敏感字段。

首期用户修改最终文本保存为 manual_revision（未重新验证），保留引擎版本；语义编辑、人工选候选及局部再生成在 v0.2 实施，修改创建派生运行或 revision，引用父运行与配置版本，重新检查受影响依赖和全局语义。禁止直接覆盖已通过校验的历史版本。

## 16. REST API 契约

统一前缀 /api/v1，JSON UTF-8，OpenAPI 生成接口规范。成功返回资源或分页对象；错误返回 {code,message,request_id,details?}，不包含堆栈或密钥。分页 limit 默认 20、最大 100，稳定排序 (created_at,id)。资源 ID 不可预测；访问校验在服务端执行。

| 方法及路径 | 功能 |
| --- | --- |
| POST /auth/login; POST /auth/logout; GET /auth/me | 本地用户会话 |
| POST /runs | 创建任务，返回 202、run_id、status、events_url |
| GET /runs; GET /runs/{id} | 列表及运行详情 |
| GET /runs/{id}/events | SSE 事件回放与订阅 |
| GET /runs/{id}/modules | 模块及可用候选详情 |
| GET /runs/{id}/result | 最终结果；正文未保留且已清除时返回 410 |
| POST /runs/{id}/cancel | 幂等取消请求 |
| POST /runs/{id}/retry | 以新 run_id 重试，记录父运行 |
| POST /runs/{id}/revisions | 保存用户编辑副本，标注未重新校验 |
| DELETE /runs/{id} | 仅删除终态运行及所属资产 |
| GET/POST /providers; GET/PATCH/DELETE /providers/{id} | 供应商 CRUD |
| POST /providers/{id}/test | 有限预算、超时和限流的连通性测试 |
| GET/POST /models; GET/PATCH/DELETE /models/{id} | 模型 CRUD |
| GET/POST /routing-policies; GET/PATCH/DELETE /routing-policies/{id} | 路由策略及版本 |
| GET/POST /profiles; GET/PATCH/DELETE /profiles/{id} | 文体策略及版本 |
| GET/PATCH /settings | 数据保留、全局额度等配置 |
| GET /health/live; GET /health/ready | 最小健康信息，不泄露配置 |

POST /runs 请求示例（源文本为占位值）：

    {
      "mode": "rewrite",
      "sources": [{"source_id":"s1","text":"原始文本","origin":"manual"}],
      "profile_id":"news",
      "routing_policy_id":"balanced",
      "intent":"",
      "retention":"metadata_only",
      "budget":{"max_calls":30,"max_total_tokens":20000}
    }

请求可使用 Idempotency-Key；相同用户、键及请求摘要返回原运行，摘要不一致返回 409；前端重发须复用同一键。服务端校验策略引用、预算上限、输入字数、请求体大小、模型能力及数据发送授权。PATCH 配置携带版本号或 If-Match，冲突返回 409/412；被历史引用的配置使用停用或软删除，不破坏快照。常见状态码 400/422 输入错误、401 未认证、403 禁止访问、404 不存在、409 冲突、410 内容已清除、429 超出额度、503 服务不可用。

## 17. 异步任务与 SSE

应用层状态 queued -> running -> succeeded / needs_review / failed / cancelled；running 下包含原有引擎阶段状态。取消先设置 cancelling 标志，停止新任务派发，尽力取消正在执行的请求并结算预算；完成与取消竞争采用事务条件更新，终态不可逆。服务重启时未执行 queued 可恢复；先前 running 标为 interrupted（failed 的错误原因），不自动重复调用供应商；用户显式重试产生新运行。首期不提供跨进程断点续跑。

使用 SQLite 持久化队列、状态及元数据事件，单实例 worker 以事务领取任务；限制队列长度、同时运行数、全局/供应商/模型并发。SSE 采用同源会话 Cookie 鉴权，Content-Type: text/event-stream，事件有单调递增的 run 内 seq：

    id: 12
    event: module.completed
    data: {"run_id":"r1","seq":12,"stage":"generating","module_id":"m2","status":"completed","model_id":"light","elapsed_ms":820}

事件类型：run.queued、run.started、stage.started、stage.completed、module.started、module.completed、candidate.evaluated、route.escalated、usage.updated、run.finished、run.failed、run.cancelled。事件默认不含正文或密钥；正文可通过受认证资源接口按保留策略获取。发送心跳，支持 Last-Event-ID 回放，客户端按 seq 去重；游标过期重新拉取快照再订阅，不重建任务。事件写入与状态更新同一事务，反向代理关闭 SSE 缓冲；终态事件后关闭连接。短期正文资产仅供当前运行结果展示，受限保留时间由设置控制，过期明确返回 410。

## 18. 数据库与持久化

首期 SQLite WAL、foreign_keys=ON、busy_timeout；事务短小，不在模型请求期间持有写事务。Alembic 管理迁移，时间统一 UTC ISO 8601，UI 按用户时区展示；费用使用 Decimal 或定点整数，不使用浮点累加金额。

| 表 | 关键字段与关系 |
| --- | --- |
| users / sessions | user_id、password_hash、session_token_hash、expires_at |
| providers | id、name、type、base_url、credential_ref、enabled、version |
| models | id、provider_id FK、upstream_model、tier、capabilities_json、limits_json、pricing_json、version |
| routing_policies / routing_versions | id、name、version、policy_json、created_at |
| profiles / profile_versions | id、name、version、rules_json、created_at |
| runs | id、user_id、parent_run_id、mode、status、stage、snapshot_json、retention、created_at、finished_at、error_code |
| run_assets | id、run_id FK、kind、content、expires_at；原始资料、IR、计划、候选及正文按保留策略存储 |
| module_runs | id、run_id FK、module_id、status、complexity、selected_candidate_id、attempt_count |
| inference_calls | id、run_id FK、module_id、model_id、operation、attempt、status、usage_json、estimated_cost、latency_ms、reason |
| run_events | run_id FK、seq、type、payload_json、created_at；联合唯一键 |
| revisions | id、run_id FK、parent_revision_id、origin、validation_status、content、created_at |
| idempotency_keys | user_id、key、request_digest、run_id、expires_at；联合唯一键 |
| settings | key、value_json、version |

索引：runs(user_id,created_at)、runs(status,created_at)、inference_calls(run_id)、run_events(run_id,seq)、run_assets(expires_at)。运行快照固定模型标识、路由/文体版本、价格、预算，不包含凭证值。模型配置变化不影响已有运行快照；凭证撤销即时生效。删除运行应级联清理资产、事件、调用及修订，历史引用可置空或保存非正文标识。删除策略须说明备份保留期，不能保证已备份数据即时消失。

默认 metadata_only：持久保留运行元数据及脱敏事件；正文仅在当前会话/短期资产中保存，默认 TTL 建议 1 小时（可配置）；显式 retain_content 才允许长期历史详情。前端明确展示选择，不默认记录候选正文日志。用户主动保存修订属于明确保存动作。资产到期清理、运行删除、导出需测试。

## 19. 凭证及服务安全

首期默认本地单用户认证，首次部署通过安全初始化设置账号密码，无固定默认密码。密码 Argon2id 哈希；随机会话 token 仅存哈希，Cookie HttpOnly、SameSite、HTTPS 下 Secure；状态变更使用 CSRF 校验及 Origin 检查。登录限流，会话过期及注销失效。默认绑定本机或受控局域网，公网部署必须配置 TLS、反向代理与访问控制。

供应商凭证优先使用 env:NAME 引用，由 Infisical 或环境注入；UI 管理引用而非读取原始密钥。首期不提供明文存储或密钥回显；未来若需 UI 录入密钥，单独批准加密存储、主密钥轮换与备份方案。连接测试只发送固定无敏感内容的最小请求，明确可能产生费用。可信管理员配置 endpoint；限制协议、禁止 URL 内凭证、重定向默认禁用；默认阻断元数据服务、回环和内网目标，用户显式配置本地模型 allowlist 例外，并验证解析地址防止 DNS 重绑定。输入文本不能控制网络目标。日志、SSE、导出均不包含认证头或密钥。

## 20. 部署与运维

单仓库、前端构建静态资源由 Web 服务提供，反向代理 /api 至后端；Docker Compose 包含 web 与 backend，或构建统一镜像，保持同源访问。后端单 worker，数据目录挂载持久卷，配置及密钥通过只读挂载/环境注入；容器非 root，健康检查、资源限制、优雅停止。默认端口及镜像标签可配置；不提交 .env。启动前执行迁移，失败不启动服务。

备份 SQLite 使用在线 backup API 或停机一致性备份，不只复制活跃 WAL 数据库主文件；同时备份必要配置和加密/外部凭证引用，密钥按独立策略管理。恢复先验证备份和 schema，保留迁移前快照；不支持逆向迁移时回滚应用镜像及对应数据库快照。README 应提供安装、初始化、模型配置、升级、备份、恢复与排错步骤。

## 21. Web 验收与发布门禁

- MockProvider 端到端：登录、配置两级以上模型、提交生成/改写、观察升级及 SSE、获取结果、编辑副本、查看历史。
- 断线、刷新、重复提交、取消竞争、进程重启、队列满、预算耗尽、模型停用、配置版本冲突均有确定状态。
- 测试密钥不回显、未登录接口拒绝、CSRF、恶意 Markdown、endpoint 安全、正文 TTL/删除、保留配置快照。
- Compose 重建保留数据库；备份恢复后历史与配置一致；密钥缺失时明确报错。
- 三种文体回归及 A–E 实验工具不因 Web 接入而失效；真实 API 实验显式启用。
- v0.1 交付以可运行的 Web 产品及独立核心 SDK/CLI 为准；语义编辑及实验 UI 属于下一版本，不将其标记为已交付。

## 22. 版本记录

v0.1：核心引擎及直接 API 异构推理规格。v0.2：增加 Web 产品形态、前后端分离、REST/SSE、数据库、认证、安全部署与端到端验收。原核心治理协议保持，具体依赖版本、运行额度、TTL、UI 细节仍需开发验证。
