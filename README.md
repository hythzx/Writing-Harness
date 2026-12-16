# Writing Harness

面向中文新闻、技术文档与工作日报的独立写作工作台。Python 负责语义解析、表达规划、候选生成与评估、局部升级、受限协调及全文检查。Web 工作台、REST API、CLI 和 Python SDK 共用核心引擎。

首版支持单用户、单实例。预置的 light、standard、strong 均为离线模拟模型，按来源回放原文，评分为测试值。使用真实模型需自行配置 OpenAI 兼容的 Chat Completions 接口。

[治理方案](docs/governance.md) · [需求](docs/requirements.md) · [规格](docs/spec.md) · [离线配置示例](examples/config.example.yaml)

## 启动工作台

需要 Docker Compose v2。在仓库根目录执行以下命令。首次启动从环境读取管理员密码并生成 Argon2id 哈希。请将密码保存至密码管理器。

```sh
umask 077
cp .env.example .env
# 编辑 .env，将 WH_PASSWORD 设置为至少 12 位的随机密码
docker compose up -d --build --wait
docker compose ps
```

打开 [本地工作台](http://127.0.0.1:8080)，输入管理员密码。在工作台载入示例、执行改写，检查过程、候选和结果。服务就绪后可以清空 .env 中的 WH_PASSWORD 并重建容器。已有密码不会被环境变量覆盖。默认端口 8080，仅发布到宿主机回环地址。WH_PORT 与 WH_ORIGIN 应同步修改，浏览器来源须完全一致，包括协议、主机和端口。

- **写作工作台**支持生成与改写，可选择文体和调度策略。候选在模块生成期间独立评估，协调阶段只接受白名单操作。待复核和失败均需检查执行明细。
- **任务历史**支持筛选、详情、导出、取消、重试和删除。重试使用当前配置，创建关联父任务的新运行，可能计费。中断的运行标记失败，排队任务在重启后继续。
- **正文保留**默认为任务结束后 60 分钟，过期后正文接口返回 410。勾选保留正文后随任务保存。主动保存的编辑副本独立保留到任务删除，标为未重新校验。系统设置默认保留任务 30 天。缩短任务保留期限可能清除旧任务，临时正文期限在运行结束时确定。
- **数据范围**包括来源、意图、语义、候选和结果。数据库及导出文件含私人数据，部署时应保护卷、磁盘和备份。删除任务不追溯已导出的文件、备份或供应商记录。

## 配置推理服务

1. 在 .env 中添加 WH_KEY_PRIMARY 等环境变量，或者由外部密钥管理器向容器注入。使用 `docker compose up -d --force-recreate --wait` 更新进程环境。密钥仅在运行时读取，不能填入服务地址、模型名称、文体或前端表单。
2. 在模型管理新增供应商，类型为 openai_compatible，填写含版本路径的 HTTPS 地址及引用 `env:WH_KEY_PRIMARY`，确认数据发送授权。请求路径在基址后追加 /chat/completions。可配置多个供应商。仅对可信内网服务将精确基址列入 WH_LOCAL_ENDPOINTS，多个基址用英文逗号隔开。容器内的 127.0.0.1 指向容器自身。禁止重定向和链路本地地址。
3. 在模型页创建独立模型标识，选择供应商、上游模型、级别、上下文、最大输出、并发和阶段能力。确认支持 JSON Schema 后再启用对应选项。价格单位为美元 / 百万 token，输入、输出需分别填写。供应商测试会对其首个启用模型发送固定请求，可能产生费用。
4. 复制均衡策略。将**全部阶段**改为真实模型标识，按逗号分隔指定顺序。简单生成可填轻量、通用、强模型，复杂生成和评估优先通用或强模型，解析、规划、协调和终检使用强模型。禁止在同一策略中混用离线模拟和真实推理。修改仅影响之后提交的任务。建议先用非敏感短文验证。
5. 候选数默认 2，每次局部任务最多尝试 3 次。开启动态升级时，候选均未通过才使用后续模型。系统设置中的全局推理并发上限默认为 16，修改后对新任务生效。模型上下文检查仍考虑单次最大输出。调用统计来自供应商返回的用量，缺少用量时标记未知并单列已知部分。缺少用量或价格时总费用显示未知，不影响模型选择。超时或取消后远端仍可能计费。

服务只支持一个后端进程。反向代理应使用 HTTPS，配置 WH_ORIGIN 为实际外部来源，关闭 SSE 缓冲和缓存，延长读取超时，使用受控网络与访问控制。会话有效期 12 小时。禁止将未经保护的服务暴露到公网。

## 语义解析与原文核对

解析模型引用原文短句，Python 在指定来源中定位并生成字符区间。原词以来源中的写法为准。仅提供字符位置的旧响应仍可使用。引用含糊或受保护的名称、数字等无法核实时，系统附带核对问题重新解析一次，可能额外计费。

若任务仍提示 unsupported_literal（原词不匹配）或 invalid_evidence（引用无法定位），打开任务详情的「查看执行明细」核对引文及原词。诊断片段按正文保留期限清理，事件和常规报告只记录错误类型和数量。旧版本失败的任务没有这些片段，正文尚在时可重试。

## 模型流式调用与超时

所有真实推理阶段和供应商连接测试都通过 OpenAI 兼容的 `POST /chat/completions` 请求 SSE，发送 `stream: true`。默认请求 `stream_options.include_usage`。若网关明确拒绝此参数，编辑供应商并关闭“请求流式 Token 统计”（YAML 中设 `stream_usage: false`），仍使用 SSE。网关直接返回普通 JSON 时也能读取，无需重复提交。

调度策略中的时间均按单次调用计算。旧配置自动采用新增字段的默认值。

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| first_token_timeout_s | 120 秒 | 等待 HTTP 响应头、收到响应头后等待首个有效输出，各自使用该时限 |
| timeout_s | 60 秒 | 开始输出后允许的连续空闲时间，收到正文或推理片段后重新计时，注释心跳不延长等待 |
| total_timeout_s | 600 秒 | 整次请求时限，包括解析地址、连接及接收响应 |

在任务执行明细查看超时阶段。响应头或首个输出超时时，检查服务排队时间、网关是否缓冲 SSE。流式空闲超时时，检查上游是否停止输出。请求总时长超时时，可根据模型速度调整总时限。供应商连接测试使用独立的 90 秒总时限。

服务端只拼接正文片段，推理内容不写入正文。收到结束标记或正常停止并关闭连接后再做 JSON 和结构校验。未完成的片段不发布到工作台。浏览器继续通过任务 SSE 查看进度。

## 独立运行

使用 Python 3.12，CLI 与 SDK 无需安装 Web 依赖。默认使用内置模拟配置。真实调用时复制示例为 config.yaml，按模型、供应商和策略填写配置，导出对应环境变量并显式添加 --live。CLI 与 Web 的配置独立。

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
writing-harness validate-config --config examples/config.example.yaml
printf '当前版本不支持自动升级。' | writing-harness rewrite --profile technical --report /tmp/run.json
writing-harness benchmark --dataset benchmarks/sample.jsonl --strategy all --output /tmp/results.jsonl
```

generate 和 rewrite 均支持 --input、--output、--profile、--intent、--policy 和 --report。输入可为纯文本、Markdown 或包含 sources 数组的 JSON 文件。标准输入输出使用短横线。单次写作只在成功时替换正文，报告不含正文。退出码 0、2、3、4、130 分别表示成功、输入或配置无效、待复核、失败、取消。实验输出包含正文，需按私人资料保管。

```python
import asyncio
from writing_harness import RunRequest, run

request = RunRequest(mode="rewrite", profile_id="technical",
                     sources=[{"source_id":"s1","text":"版本 2.1 尚未发布。"}])
result = asyncio.run(run(request))
print(result.status, result.text)
```

REST 前缀 /api/v1。登录后访问 /api/v1/openapi.json。写请求需携带与 WH_ORIGIN 一致的 Origin。POST /auth/login 提交 password 字段，后续请求使用会话 Cookie，写入同时传 X-CSRF-Token，值取自登录响应或 GET /auth/me。POST /runs 支持 Idempotency-Key，重发同一请求时复用原键。按响应中的 events_url 建立 SSE 连接，Last-Event-ID 支持事件续传。公开探针仅提供 /api/v1/health/live 与 /api/v1/health/ready。

## 开发与验证

```sh
pip install -e '.[web,test]'
(cd frontend && npm ci && npm run build)
pytest -q
# 首次手动启动前导出 WH_PASSWORD
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8080 --workers 1 --no-access-log
```

前端使用 Node 24。开发时可另启 npm run dev，将后端 WH_ORIGIN 设置为开发页面实际地址。浏览器回归脚本 tests/browser.py 依赖 Playwright 和 Chromium，请仅对空白的本地模拟实例执行。GitHub Actions 包含构建、离线测试、浏览器流程、Compose 重建和修订持久化检查。

实验 CLI 提供 A 直接生成、B 提示词润色、C 单候选、D 多候选、E1 全强、E2 全轻、E3 固定异构、E4 复杂度路由、E5 动态升级。A、B 仅作实验对照，不执行完整语义拆解。示例数据只用于检查执行路径。真实供应商兼容性、盲评、语义质量及成本优势尚待实测。

## 备份、升级和恢复

备份前确认数据卷可用。以下命令使用 SQLite 在线备份接口生成一致快照并检查完整性。备份包含账号哈希和可能仍有效的会话，请加密保管。凭证在独立密钥系统备份。

```sh
umask 077
backup=$(mktemp -d)
docker compose exec -T writing python -m backend.storage /tmp/writing-backup.db
docker compose cp writing:/tmp/writing-backup.db "$backup/writing.db"
docker compose cp writing:/app/data/writing.argon2 "$backup/writing.argon2"
docker compose exec -T writing rm /tmp/writing-backup.db
echo "$backup"
```

旧版本升级时自动迁移系统设置与调度策略，保留历史快照。自定义 YAML 请删除各策略的 budget 段，API 调用方请移除请求中的同名字段。

升级前保存原镜像标签、配置及对应快照，更新代码后运行 `docker compose up -d --build --wait`。启动时执行 Alembic 迁移。恢复前另备份当前实例，停止服务，验证快照完整性及迁移版本，确认与目标镜像匹配。以下命令使用新目录保存原卷文件，避免旧 WAL 混入。将 backup 指向待恢复目录。

```sh
docker compose stop writing
docker compose run --rm --no-deps -v "$backup:/restore:ro" --user 0 writing python -c '
import os, pathlib, shutil, sqlite3, tempfile
root = pathlib.Path("/app/data")
src = pathlib.Path("/restore")
with sqlite3.connect("file:/restore/writing.db?mode=ro", uri=True) as con:
    assert con.execute("pragma integrity_check").fetchone()[0] == "ok"
    assert con.execute("select version_num from alembic_version").fetchone()[0] in ("0001", "0002")
assert (src/"writing.argon2").read_text().startswith("$argon2id$")
old = tempfile.mkdtemp(dir=root)
for f in root.glob("writing.*"):
    shutil.move(f, old)
for name in ["writing.db", "writing.argon2"]:
    shutil.copyfile(src/name, root/name)
    os.chown(root/name, 10001, 10001)
    os.chmod(root/name, 0o600)
with sqlite3.connect(root/"writing.db") as con:
    con.execute("delete from sessions")
'
docker compose up -d --wait
```

恢复后核对登录、配置版本、任务数量与修订。若迁移失败，使用原镜像及配套快照回滚。备份清理需另设周期。登录报 origin 时检查浏览器地址，missing_key 时检查容器环境变量，context_limit 时缩短资料或改用更大上下文。

## 实现边界

首版将单用户账号哈希放在数据卷内。SQLite 使用版本化配置表、运行快照、事件、正文资产和修订，模块和调用详情记录在事件与资产中。语义判断依赖模型，引用范围和保护字面量校验不能替代外部事实核查。首版不提供跨进程断点续跑、语义编辑、人工盲评界面、语料学习或第三方 Harness。
