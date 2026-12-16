<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useSession } from "./store";
import { Plus, X } from "lucide-vue-next";
const props = defineProps<{ page: string }>();
const s = useSession();
const group = ref("providers");
const kind = computed(() =>
  props.page === "models"
    ? group.value
    : props.page === "routing"
      ? "routing-policies"
      : props.page,
);
const rows = computed(() => s.config[kind.value] || {});
const id = ref(""),
  editing = ref(false),
  create = ref(false),
  draft = ref<any>({}),
  versions = ref<any[]>([]);
const labels: Record<string, string> = {
  name: "名称",
  type: "接口类型",
  base_url: "服务地址（含 /v1）",
  credential_ref: "凭证引用 · env:WH_KEY_NAME",
  enabled: "启用",
  allow_data: "授权向该服务发送资料",
  concurrency_limit: "并发上限",
  model: "上游模型名称",
  provider: "供应商",
  tier: "能力级别",
  capabilities: "支持阶段（逗号分隔）",
  structured_output: "支持 JSON Schema",
  context_limit: "上下文上限",
  max_output_tokens: "输出上限",
  input_per_million: "输入美元 / 百万 token",
  output_per_million: "输出美元 / 百万 token",
  price_version: "价格版本",
  language: "语言",
  rules: "写作规则",
  format: "格式",
  runtime: "执行参数",
  routing: "模型顺序（逗号分隔）",
  candidate_count: "候选数",
  max_attempts_per_module: "每模块最大尝试次数",
  max_concurrency: "并发数",
  timeout_s: "流式空闲超时（秒）",
  first_token_timeout_s: "首个输出等待（秒）",
  total_timeout_s: "单次请求总超时（秒）",
  stream_usage: "请求流式 Token 统计",
  threshold: "语义阈值",
  dynamic: "质量不达标时升级",
  ttl_minutes: "临时正文保存分钟数",
  retention_days: "任务保留天数",
  global_concurrency: "全局推理并发上限（1–16）",
  queue_limit: "排队及运行总上限",
  semantic_parse: "语义解析",
  expression_plan: "表达规划",
  simple_generate: "简单生成",
  complex_generate: "复杂生成",
  semantic_evaluate: "语义评估",
  global_coordinate: "全局协调",
  final_check: "最终校验",
};
const choices = computed<Record<string, string[]>>(() => ({
  type: ["mock", "openai_compatible"],
  tier: ["L1", "L2", "L3"],
  provider: Object.keys(s.config.providers || {}),
}));
const clone = (v: any) => JSON.parse(JSON.stringify(v));
function open(k: string, copy = false) {
  create.value = copy;
  id.value = copy ? "" : k;
  draft.value = clone(
    kind.value === "settings"
      ? rows.value
      : rows.value[k] || Object.values(rows.value)[0],
  );
  if (kind.value === "providers") draft.value.stream_usage ??= true;
  if (kind.value === "routing-policies") {
    draft.value.runtime.first_token_timeout_s ??= 120;
    draft.value.runtime.total_timeout_s ??= 600;
  }
  if (copy) {
    delete draft.value.version;
    if (draft.value.name) draft.value.name += " 副本";
  }
  editing.value = true;
  versions.value = [];
  if (!copy && kind.value !== "settings")
    s.act(
      async () =>
        (versions.value = await s.api(kind.value + "/" + k + "/versions")),
    );
}
watch(kind, () => (editing.value = false));
function save() {
  s.act(async () => {
    const data = clone(draft.value);
    for (const k of ["input_per_million", "output_per_million"])
      if (data[k] === "") data[k] = null;
    if (create.value) data.id = id.value;
    await s.api(
      kind.value +
        (create.value || kind.value === "settings" ? "" : "/" + id.value),
      create.value ? "POST" : "PATCH",
      data,
    );
    await s.load();
    editing.value = false;
    s.notice = "配置已保存";
  });
}
function remove(k: string) {
  if (confirm("删除配置 " + k + "？历史快照会保留。"))
    s.act(async () => {
      await s.api(
        kind.value + "/" + k + "?version=" + rows.value[k].version,
        "DELETE",
      );
      await s.load();
    });
}
function probe(k: string) {
  if (confirm("将发送一条固定测试消息，可能产生费用。"))
    s.act(async () => {
      await s.api("providers/" + k + "/test", "POST", {});
      s.notice = "连接正常";
    });
}
const builtin = (k: string) =>
  kind.value === "profiles" && ["news", "technical", "report"].includes(k);
const fields = (v: any) =>
  Object.keys(v).filter((k) => !["version", "schema_version"].includes(k));
</script>
<template>
  <div class="bar">
    <div v-if="page === 'models'" class="tabs">
      <button
        v-for="k in ['providers', 'models']"
        :class="{ on: group === k }"
        @click="group = k"
      >
        {{ k === "providers" ? "供应商" : "模型" }}
      </button>
    </div>
    <span class="muted">{{
      page === "routing"
        ? "只有路线中的模型会收到资料。修改后仅对新任务生效。"
        : page === "profiles"
          ? "复制内置文体即可自定义规则。"
          : ""
    }}</span>
    <button v-if="kind !== 'settings'" class="primary" @click="open('', true)">
      <Plus />新增
    </button>
  </div>
  <section v-if="kind === 'settings'" class="sheet">
    <h3>本地管理员 · admin</h3>
    <p>Writing Harness 0.1 · SQLite · 单实例</p>
    <p v-for="key in fields(rows)">
      {{ labels[key] }}　<strong>{{ rows[key] }}</strong>
    </p>
    <p>任务到期后连同修订一并清理。单条导出与删除请前往任务历史。</p>
    <button @click="open('')">更改设置</button>
  </section>
  <section v-else class="sheet">
    <div v-for="(v, k) in rows" class="record">
      <div>
        <b>{{ v.name || v.model }}</b> <small>v{{ v.version }}</small>
        <p>
          {{ k }} ·
          {{
            v.type ||
            v.tier ||
            v.language ||
            v.runtime?.candidate_count + " 个候选"
          }}
          {{ v.enabled === false ? " · 已停用" : "" }}
        </p>
        <p>{{ v.rules || v.base_url || v.provider }}</p>
      </div>
      <div class="actions">
        <button v-if="kind === 'providers'" @click="probe(String(k))">
          测试</button
        ><button @click="open(String(k), true)">复制</button
        ><template v-if="!builtin(String(k))"
          ><button @click="open(String(k))">编辑</button
          ><button @click="remove(String(k))">删除</button></template
        >
      </div>
    </div>
  </section>
  <div class="shade" v-if="editing">
    <form class="drawer" @submit.prevent="save">
      <div class="bar">
        <h3>{{ create ? "新增配置" : id || "系统设置" }}</h3>
        <button type="button" @click="editing = false" aria-label="关闭">
          <X />
        </button>
      </div>
      <label v-if="create"
        >标识（英文、数字、下划线或短横线）<input
          required
          pattern="[a-zA-Z0-9_\-]{1,64}"
          v-model="id"
      /></label>
      <template v-for="k in fields(draft)">
        <fieldset
          v-if="
            draft[k] && typeof draft[k] === 'object' && !Array.isArray(draft[k])
          "
        >
          <legend>{{ labels[k] }}</legend>
          <label v-for="f in fields(draft[k])"
            >{{ labels[f] || f }}
            <input
              v-if="Array.isArray(draft[k][f])"
              :value="draft[k][f].join(',')"
              @change="
                draft[k][f] = ($event.target as HTMLInputElement).value
                  .split(',')
                  .map((x) => x.trim())
              " />
            <input
              v-else-if="typeof draft[k][f] === 'boolean'"
              type="checkbox"
              v-model="draft[k][f]" />
            <input v-else type="number" step="any" v-model="draft[k][f]"
          /></label>
        </fieldset>
        <label v-else
          >{{ labels[k] || k }}
          <select v-if="choices[k]" v-model="draft[k]">
            <option v-for="v in choices[k]">{{ v }}</option>
          </select>
          <input
            v-else-if="typeof draft[k] === 'boolean'"
            type="checkbox"
            v-model="draft[k]" />
          <textarea
            v-else-if="['rules', 'format'].includes(k)"
            v-model="draft[k]" />
          <input
            v-else-if="Array.isArray(draft[k])"
            :value="draft[k].join(',')"
            @change="
              draft[k] = ($event.target as HTMLInputElement).value
                .split(',')
                .map((x) => x.trim())
            " />
          <input
            v-else-if="typeof draft[k] === 'number' || k.includes('million')"
            type="number"
            step="any"
            v-model="draft[k]" />
          <input v-else v-model="draft[k]"
        /></label>
      </template>
      <details v-if="versions.length">
        <summary>历史版本</summary>
        <pre>{{ JSON.stringify(versions, null, 2) }}</pre>
      </details>
      <button class="primary" :disabled="s.busy">保存配置</button>
    </form>
  </div>
</template>
