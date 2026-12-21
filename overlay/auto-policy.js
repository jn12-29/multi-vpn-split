import { api } from "./api.js";

async function refresh() {
  const stamp = document.getElementById("policy-sync");
  try {
    const response = await fetch("/api/auto-routes", { cache: "no-store" });
    if (!response.ok) throw new Error("No route snapshot");
    const { updated, channels } = await response.json();
    if (!updated) return;
    const checked = new Date(updated * 1000);
    const stale = Date.now() - checked.getTime() > 90000;
    stamp.textContent = (stale ? "同步延迟 · " : "上次同步 · ") + checked.toLocaleTimeString();
    const items = Object.entries(channels).map(([name, { online, networks }]) => {
      const item = document.createElement("div");
      item.className = "row";
      const label = document.createElement("strong");
      label.textContent = name;
      const badge = document.createElement("span");
      badge.className = "badge " + (online ? "is-logged_in" : "is-stopped");
      badge.textContent = online ? "在线" : "离线";
      const count = document.createElement("span");
      count.className = "muted t-sm";
      count.textContent = networks + (online ? " 条 IP 路由" : " 条保留路由");
      item.append(label, badge, count);
      return item;
    });
    document.getElementById("policy-status").replaceChildren(...items);
  } catch {
    stamp.textContent = "暂时无法获取路由状态";
  }
}

api.poll(refresh, 20000);
