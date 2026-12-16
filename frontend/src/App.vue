<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { NSpin } from "naive-ui";
import {
  Feather,
  History,
  Blocks,
  Workflow,
  BookOpen,
  Settings2,
  PanelLeft,
  LogOut,
  Play,
  Copy,
  Download,
  Save,
  Check,
  FileText,
  Activity,
  AlignLeft,
  ChevronRight,
  Square,
} from "lucide-vue-next";
import { useSession, download } from "./store";
import Editor from "./Editor.vue";
import Manage from "./Manage.vue";
const s = useSession();
const resetPage = () => location.replace("/");
const tabs = ["原始资料", "执行过程", "最终文本"];
const nav: any = {
  workspace: ["写作工作台", Feather],
  runs: ["任务历史", History],
  models: ["模型管理", Blocks],
  routing: ["调度策略", Workflow],
  profiles: ["文体管理", BookOpen],
  settings: ["系统设置", Settings2],
};
const states: any = {
  queued: "排队中",
  running: "执行中",
  cancelling: "正在取消",
  cancelled: "已取消",
  failed: "失败",
  needs_review: "待复核",
  succeeded: "已通过",
};
const evidenceMessages: Record<string, string> = {
  unsupported_literal:
    "需保留的原词未在对应引文中找到。请在执行明细核对原词和引文。",
  invalid_evidence: "引用无法在原文中唯一定位。请在执行明细核对来源及引句。",
};
const timeoutPhases: Record<string, string> = {
  dns: "域名解析",
  connect: "连接",
  headers: "响应头",
  first_token: "首个输出",
  stream_idle: "流式空闲",
  total: "请求总时长",
};
const stages: any = {
  received: "接收资料",
  parsed: "语义解析",
  planned: "表达规划",
  generating: "生成候选",
  validating: "候选校验",
  coordinating: "全局协调",
  composing: "整合正文",
  final_check: "最终校验",
};
const page = ref("workspace"),
  password = ref(""),
  loading = ref(true),
  collapsed = ref(false),
  hidden = ref(false),
  panel = ref(0);
const source = ref(""),
  output = ref(""),
  intent = ref(""),
  mode = ref("rewrite"),
  profile = ref("news"),
  policy = ref("balanced"),
  retain = ref(false);
const history = ref<any>({ items: [] }),
  status = ref(""),
  date = ref(""),
  offset = ref(0),
  detail = ref<any>(),
  reconnecting = ref(false),
  show = ref(false);
const policyData = computed(() => s.config["routing-policies"]?.[policy.value]);
const mock = computed(() =>
  Object.values<string[]>(policyData.value?.routing || {})
    .flat()
    .some(
      (i) =>
        s.config.providers?.[s.config.models?.[i]?.provider]?.type === "mock",
    ),
);
const simulated = computed(() => {
  const snap = detail.value?.snapshot.config;
  return snap
    ? Object.values<string[]>(
        snap.policies[detail.value.routing_policy_id].routing,
      )
        .flat()
        .some((i) => snap.providers[snap.models[i].provider].type === "mock")
    : mock.value;
});
const active = computed(() => detail.value && !detail.value.finished_at);
const events = computed<any[]>(() => detail.value?.events || []);
const usage = computed(
  () =>
    detail.value?.summary?.usage ||
    events.value.filter((e) => e.usage).at(-1)?.usage,
);
const elapsed = computed(() =>
  (
    (events.value.filter((e) => e.elapsed_ms != null).at(-1)?.elapsed_ms || 0) /
    1000
  ).toFixed(1),
);
const finished = computed(() =>
  events.value.filter((e) => e.kind === "stage.completed").map((e) => e.stage),
);
let stream: EventSource | undefined;
let serial = 0;
function go(path: string) {
  window.history.pushState({}, "", "/" + path);
  return route().catch((e) => (s.notice = e.message));
}
function clear() {
  stream?.close();
  serial++;
  detail.value = null;
  output.value = "";
  reconnecting.value = false;
  show.value = false;
}
async function route() {
  const [, p, i] = location.pathname.split("/");
  page.value = Object.hasOwn(nav, p) ? p : "workspace";
  if (!s.csrf) return;
  if (p === "runs" && i) {
    page.value = "detail";
    await load(i);
  } else if (p === "runs") await list();
  else if (page.value === "workspace" && detail.value && !active.value) {
    clear();
    panel.value = 0;
  }
}
async function list() {
  const start = date.value ? new Date(date.value + "T00:00:00") : null;
  const end = start && new Date(start);
  if (end) end.setDate(end.getDate() + 1);
  history.value = await s.api(
    "runs?" +
      new URLSearchParams({
        status: status.value,
        offset: String(offset.value),
        since: start?.toISOString() || "",
        until: end?.toISOString() || "",
      }),
  );
}
async function load(i: string) {
  clear();
  const seq = serial;
  const data = await s.api("runs/" + i);
  if (seq !== serial) return;
  detail.value = data;
  const a = data.assets?.request;
  source.value = a?.sources.map((x: any) => x.text).join("\n\n") || "";
  output.value = data.assets?.text || "";
  intent.value = a?.intent || "";
  mode.value = data.mode;
  profile.value = data.profile_id;
  policy.value = data.routing_policy_id;
  retain.value = data.retention === "retain_content";
  panel.value = data.finished_at && data.assets?.text ? 2 : 1;
  if (data.finished_at) return;
  let cursor = events.value.at(-1)?.seq || 0;
  const es = (stream = new EventSource(
    "/api/v1/runs/" + i + "/events?after=" + cursor,
  ));
  es.onerror = () => {
    reconnecting.value = true;
    if (es.readyState === 2)
      setTimeout(() => {
        if (seq === serial) s.act(() => load(i));
      }, 1200);
  };
  es.onopen = () => (reconnecting.value = false);
  for (const kind of [
    "run.queued",
    "run.started",
    "run.cancelling",
    "run.cancelled",
    "run.failed",
    "run.finished",
    "module.started",
    "module.completed",
    "route.escalated",
    "candidate.evaluated",
    "stage.started",
    "stage.completed",
    "evidence.checked",
    "usage.updated",
    "coordination.applied",
  ])
    es.addEventListener(kind, (e) => {
      const item = JSON.parse((e as MessageEvent).data);
      if (item.seq <= cursor || serial !== seq) return;
      cursor = item.seq;
      detail.value.events.push({ ...item, kind });
      if (item.status) detail.value.status = item.status;
      if (["run.finished", "run.failed", "run.cancelled"].includes(kind)) {
        es.close();
        load(i).catch((e) => (s.notice = e.message));
      }
    });
}
function login() {
  s.act(async () => {
    s.csrf = (
      await s.api("auth/login", "POST", { password: password.value })
    ).csrf;
    password.value = "";
    await s.load();
    await route();
  });
}
onMounted(async () => {
  try {
    s.csrf = (await s.api("auth/me")).csrf;
    await s.load();
    await route();
  } catch (e) {
    if (s.csrf) s.notice = String(e);
  } finally {
    loading.value = false;
  }
  window.onpopstate = () => s.act(route);
});
let pending = "",
  key = "";
function submit(retry = "") {
  s.act(async () => {
    const body = retry
      ? {}
      : {
          mode: mode.value,
          sources: [{ source_id: "s1", text: source.value }],
          intent: intent.value,
          profile_id: profile.value,
          routing_policy_id: policy.value,
          retention: retain.value ? "retain_content" : "metadata_only",
        };
    const fingerprint = retry + JSON.stringify(body);
    if (pending !== fingerprint) {
      pending = fingerprint;
      key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
        n.toString(16).padStart(2, "0"),
      ).join("");
    }
    const ans = await s.api(
      retry ? "runs/" + retry + "/retry" : "runs",
      "POST",
      body,
      key,
    );
    window.history.pushState({}, "", "/runs/" + ans.run_id);
    page.value = "detail";
    hidden.value = false;
    pending = "";
    await load(ans.run_id);
  });
}
function remove(id: string) {
  if (confirm("删除此任务及所有修订？"))
    s.act(async () => {
      await s.api("runs/" + id, "DELETE");
      await list();
    });
}
function revise() {
  s.act(async () => {
    const id = detail.value.id;
    await s.api("runs/" + id + "/revisions", "POST", { content: output.value });
    await load(id);
    s.notice = "已保存独立修订，未重新校验";
  });
}
function copy() {
  s.act(async () => {
    await navigator.clipboard.writeText(output.value);
    s.notice = "正文已复制";
  });
}
const width = ref(250),
  left = ref(1);
function resize(e: PointerEvent, side: number) {
  const x = e.clientX,
    w = width.value,
    l = left.value;
  window.onpointermove = (ev) => {
    if (side === 1)
      left.value = Math.max(0.6, Math.min(1.7, l + (ev.clientX - x) / 250));
    else width.value = Math.max(210, Math.min(400, w + ev.clientX - x));
  };
  window.onpointerup = () => (window.onpointermove = null);
}
</script>
<template>
  <div v-if="loading" class="login"><NSpin /></div>
  <form v-else-if="!s.csrf" class="login" @submit.prevent="login">
    <section class="sheet">
      <div class="brand"><Feather /> Writing Harness</div>
      <h2>登录写作工作台</h2>
      <label
        >管理员密码<input
          v-model="password"
          required
          type="password"
          autocomplete="current-password" /></label
      ><button class="primary" :disabled="s.busy">登录</button>
    </section>
  </form>
  <div v-else class="layout" :class="{ collapsed }">
    <aside>
      <div class="brand"><Feather /><span>Writing Harness</span></div>
      <nav>
        <button
          v-for="([name, icon], k) in nav"
          :class="{ chosen: page === k || (page === 'detail' && k === 'runs') }"
          :title="name"
          :aria-label="name"
          @click="s.act(() => go(String(k)))"
        >
          <component :is="icon" /><span>{{ name }}</span>
        </button>
      </nav>
      <button
        class="logout"
        title="退出登录"
        @click="
          s.act(async () => {
            await s.api('auth/logout', 'POST', {});
            resetPage();
          })
        "
      >
        <LogOut /><span>退出登录</span>
      </button>
    </aside>
    <main>
      <header>
        <button
          class="fold"
          aria-label="折叠导航"
          @click="collapsed = !collapsed"
        >
          <PanelLeft /></button
        ><b>{{ nav[page]?.[0] || "任务详情" }}</b
        ><small v-if="page === 'detail'"> / {{ detail?.id.slice(0, 8) }}</small
        ><NSpin v-if="s.busy" :size="16" /><span class="grow" /><small
          class="dot"
          >本地工作区</small
        ><i>WH</i>
      </header>
      <article v-if="page === 'workspace' || page === 'detail'">
        <div class="bar controls">
          <div class="tabs">
            <button
              v-for="(title, k) in { rewrite: '改写', generate: '生成' }"
              :disabled="active"
              @click="mode = k"
              :class="{ on: mode === k }"
            >
              {{ title }}
            </button>
          </div>
          <select aria-label="文体" v-model="profile" :disabled="active">
            <option v-for="(v, k) in s.config.profiles" :value="k">
              {{ v.name }}
            </option>
          </select>
          <select aria-label="策略" v-model="policy" :disabled="active">
            <option v-for="(v, k) in s.config['routing-policies']" :value="k">
              {{ v.name }}策略
            </option>
          </select>
          <span class="grow" /><label title="默认仅短期保留正文"
            ><input
              type="checkbox"
              v-model="retain"
              :disabled="active"
            />保留正文</label
          >
          <button
            v-if="active"
            @click="
              s.act(() => s.api('runs/' + detail.id + '/cancel', 'POST', {}))
            "
          >
            <Square />取消
          </button>
          <button
            v-else
            class="primary"
            @click="submit()"
            :disabled="s.busy || !source.trim()"
          >
            <Play />开始{{ mode === "rewrite" ? "改写" : "生成" }}
          </button>
        </div>
        <div class="brief">
          <Feather /><input
            v-model="intent"
            :disabled="active"
            placeholder="写作意图（选填），例如保留原有语气，压缩到 200 字以内"
            aria-label="写作意图"
          /><small v-if="mock">离线模拟 · 回放原文</small
          ><small v-else>真实模型 · 可能计费</small>
        </div>
        <div class="mobile tabs">
          <button
            v-for="(v, i) in tabs"
            @click="panel = i"
            :class="{ on: panel === i }"
          >
            {{ v }}
          </button>
        </div>
        <div
          class="columns"
          :style="{
            gridTemplateColumns:
              left +
              'fr 6px ' +
              (hidden ? '0px 0px ' : width + 'px 6px ') +
              '1fr',
          }"
        >
          <section :class="{ visible: panel === 0 }">
            <h3>
              <FileText />原始资料<span class="grow" /><button
                v-if="!detail && !source"
                @click="
                  source =
                    'Firmkit 提供域名、邮箱和 Stripe 支付接入。Homelo 提供欧洲民宿搜索。'
                "
              >
                载入示例</button
              ><button v-if="hidden" @click="hidden = false">展开过程</button>
            </h3>
            <Editor
              v-model="source"
              :key="(detail?.id || 'new') + String(!!active)"
              :locked="!!active"
              label="原始资料"
              :hint="
                detail && !detail.assets
                  ? '正文已清除，仅保留运行记录。'
                  : '在此输入或粘贴原文…'
              "
            />
            <footer>
              {{ source.length }} 字符<span class="grow" />{{
                retain
                  ? "随任务保存"
                  : "临时保存 " + s.config.settings?.ttl_minutes + " 分钟"
              }}
            </footer>
          </section>
          <div class="grip" @pointerdown="resize($event, 1)" />
          <section class="process" :class="{ visible: panel === 1, hidden }">
            <h3>
              <Activity />执行过程<span class="grow" /><button
                class="fold"
                title="收起过程"
                @click="hidden = true"
              >
                <ChevronRight />
              </button>
            </h3>
            <div class="steps">
              <div
                v-for="(v, k, i) in stages"
                :class="{
                  done: finished.includes(k),
                  current:
                    events.filter((e) => e.stage).at(-1)?.stage === k && active,
                }"
              >
                <i
                  ><Check v-if="finished.includes(k)" /><template v-else>{{
                    Number(i) + 1
                  }}</template></i
                >{{ v }}
              </div>
            </div>
            <div class="metrics">
              <p v-if="detail">
                {{ simulated ? "本次为模拟运行" : "本次为真实推理" }}
              </p>
              <b :class="detail?.status">{{
                reconnecting ? "正在重连" : states[detail?.status] || "等待执行"
              }}</b>
              <p>
                模块
                {{
                  events.filter((e) => e.kind === "module.completed").length
                }}　调用 {{ usage?.calls || 0 }} 次　{{ elapsed }} s
              </p>
              <p>
                <span v-if="usage?.tokens == null"
                  >Token 用量未知<span v-if="usage?.known_tokens"
                    >（已知 {{ usage.known_tokens }}）</span
                  ></span
                >
                <span v-else
                  >{{ usage.tokens }} tokens{{
                    usage.estimated_tokens ? "（历史估算）" : ""
                  }}</span
                >
                ·
                {{
                  usage?.estimated_cost_usd == null
                    ? "费用未知"
                    : "$" + usage.estimated_cost_usd
                }}
              </p>
              <p v-if="detail?.summary?.issues?.length" class="needs_review">
                {{
                  detail.summary.issues
                    .map((code: string) => evidenceMessages[code] || code)
                    .join(" / ")
                }}
              </p>
              <button v-if="detail" @click="show = true">
                查看执行明细 <ChevronRight />
              </button>
            </div>
          </section>
          <div class="grip" @pointerdown="resize($event, 2)" />
          <section :class="{ visible: panel === 2 }">
            <h3>
              <AlignLeft />最终文本<span class="grow" /><button
                aria-label="复制"
                title="复制"
                @click="copy"
                :disabled="!output"
              >
                <Copy /></button
              ><button
                aria-label="下载"
                title="下载"
                @click="download('writing.md', output)"
                :disabled="!output"
              >
                <Download />
              </button>
            </h3>
            <Editor
              v-model="output"
              :key="(detail?.id || 'new') + String(!!active)"
              :locked="!!active"
              label="最终文本"
              hint="执行完成后，正文将显示在这里。"
            />
            <footer>
              {{ output.length }} 字符<span class="grow" /><strong
                :class="detail?.status"
                >{{
                  output && output !== detail?.assets?.text
                    ? "手工编辑 · 未校验"
                    : states[detail?.status]
                }}</strong
              ><button
                v-if="detail?.assets?.text"
                @click="revise"
                :disabled="!output || output === detail.assets.text"
              >
                <Save />保存副本
              </button>
            </footer>
          </section>
        </div>
        <div class="shade" v-if="show && detail">
          <div class="drawer">
            <div class="bar">
              <h3>执行明细 · 自动评估</h3>
              <button @click="show = false">关闭</button>
            </div>
            <button
              @click="
                download(detail.id + '.json', JSON.stringify(detail, null, 2))
              "
            >
              导出任务 JSON
            </button>
            <section
              v-for="(checks, index) in detail.assets?.evidence_checks"
              :key="index"
            >
              <h4>第 {{ Number(index) + 1 }} 次引文核对</h4>
              <div v-for="issue in checks">
                <b>{{ issue.unit_id }}</b>
                <template v-if="issue.literal != null">
                  <p>待核对原词「{{ issue.literal }}」</p>
                  <p v-for="quote in issue.quotes">引文「{{ quote }}」</p>
                </template>
                <p v-else>
                  来源 {{ issue.source_id }} ·
                  {{ issue.quote || "位置 " + issue.start + "–" + issue.end }}
                </p>
              </div>
            </section>
            <p
              v-for="e in events.filter(
                (e) => e.operation || e.score != null || e.reason,
              )"
            >
              {{ e.module_id }} {{ e.operation || e.kind }} · {{ e.model_id }}
              {{ e.latency_ms != null ? e.latency_ms + " ms" : "" }}
              {{ e.score }}
              {{
                e.timeout_phase
                  ? timeoutPhases[e.timeout_phase] + "超时"
                  : e.error || e.reason || e.issues
              }}
            </p>
            <details v-for="k in ['assets', 'snapshot', 'revisions', 'events']">
              <summary>
                {{
                  (
                    {
                      assets: "资料、语义与候选",
                      snapshot: "配置快照",
                      revisions: "手工修订（未校验）",
                      events: "全部事件",
                    } as any
                  )[k]
                }}
              </summary>
              <pre>{{ JSON.stringify(detail[k], null, 2) }}</pre>
            </details>
          </div>
        </div>
      </article>
      <article v-else-if="page === 'runs'">
        <div class="bar">
          <select
            v-model="status"
            @change="
              offset = 0;
              list();
            "
          >
            <option value="">全部状态</option>
            <option v-for="(v, k) in states" :value="k">{{ v }}</option></select
          ><input
            type="date"
            v-model="date"
            @change="
              offset = 0;
              list();
            "
          /><span class="grow" />共 {{ history.total }} 条
        </div>
        <section class="sheet">
          <p v-if="!history.items.length">暂无任务</p>
          <div class="record" v-for="r in history.items">
            <div>
              <b
                >{{ s.config.profiles?.[r.profile_id]?.name || r.profile_id }} ·
                {{ r.mode === "generate" ? "生成" : "改写" }}</b
              >　<strong :class="r.status">{{ states[r.status] }}</strong>
              <p>
                {{ new Date(r.created_at).toLocaleString() }} ·
                {{ r.id.slice(0, 8) }} ·
                {{ r.retention === "retain_content" ? "保留正文" : "仅元数据" }}
              </p>
            </div>
            <div class="actions">
              <button @click="go('runs/' + r.id)">详情</button
              ><button v-if="r.finished_at" @click="submit(r.id)">重试</button
              ><button v-if="r.finished_at" @click="remove(r.id)">删除</button>
            </div>
          </div>
          <div class="bar">
            <button
              :disabled="offset === 0"
              @click="
                offset -= 20;
                list();
              "
            >
              上一页</button
            ><button
              :disabled="offset + 20 >= history.total"
              @click="
                offset += 20;
                list();
              "
            >
              下一页
            </button>
          </div>
        </section>
      </article>
      <article v-else><Manage :page="page" /></article>
    </main>
  </div>
  <button v-if="s.notice" role="alert" class="toast" @click="s.notice = ''">
    {{ s.notice }}　×
  </button>
</template>
