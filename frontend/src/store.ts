import { defineStore } from "pinia";
const hints: Record<string, string> = {
  mixed_mock_live: "请为全部阶段指定真实模型，避免混用模拟评估",
  origin: "请核对 WH_ORIGIN 与浏览器地址",
  invalid_password: "密码不正确",
  invalid_input: "请检查输入和预算范围",
  configuration: "配置无效，请检查必填字段、引用和服务地址",
  version: "版本已变化，请刷新后再编辑",
  expired: "正文已过期，仅保留元数据",
  budget_limit: "预算超出策略或系统上限",
  route_unavailable: "请检查模型启用状态、价格与发送授权",
  missing_model: "请先添加并启用模型",
  duplicate_id: "标识已使用，请更换",
  rate_limit: "请求频繁，请稍后重试",
  missing_key: "请检查服务端凭证环境变量",
};
export const useSession = defineStore("session", {
  state: () => ({
    csrf: "",
    notice: "",
    busy: false,
    config: {} as Record<string, any>,
  }),
  actions: {
    async api(path: string, method = "GET", body?: any, key?: string) {
      const res = await fetch("/api/v1/" + path, {
        method,
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": this.csrf,
          ...(key ? { "Idempotency-Key": key } : {}),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (res.status === 401) this.csrf = "";
      const data = await res.json();
      if (!res.ok) throw Error(hints[data.code] || data.code || "请求失败");
      return data;
    },
    async load() {
      await Promise.all(
        ["profiles", "routing-policies", "providers", "models", "settings"].map(
          async (k) => (this.config[k] = await this.api(k)),
        ),
      );
    },
    async act(fn: () => Promise<unknown>) {
      if (this.busy) return;
      this.busy = true;
      this.notice = "";
      try {
        await fn();
      } catch (e) {
        this.notice = e instanceof Error ? e.message : "连接异常";
      } finally {
        this.busy = false;
      }
    },
  },
});
export function download(name: string, text: string) {
  const url = URL.createObjectURL(
    new Blob([text], { type: "text/plain;charset=utf-8" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
