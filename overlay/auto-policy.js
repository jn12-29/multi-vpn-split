import { api } from "./api.js";

async function refresh() {
  const stamp = document.getElementById("policy-sync");
  try {
    const response = await fetch("/api/auto-routes", { cache: "no-store" });
    if (!response.ok) throw new Error("No route snapshot");
    const { updated, channels, recovery } = await response.json();
    if (!updated) return;
    const checked = new Date(updated * 1000);
    const stale = Date.now() - checked.getTime() > 90000;
    stamp.textContent = (stale ? "同步延迟 · " : "上次同步 · ") + checked.toLocaleTimeString();
    const items = Object.entries(channels).map(([name, { online, networks, forwarding, authenticated, checks }]) => {
      const item = document.createElement("div");
      item.className = "row";
      const label = document.createElement("strong");
      label.textContent = name;
      const badge = document.createElement("span");
      badge.className = "badge " + (online ? "is-logged_in" : "is-stopped");
      badge.textContent = online ? "在线" : forwarding ? "隧道已建立 · 业务探测失败" :
        authenticated ? "认证成功 · 等待隧道" : "离线";
      const count = document.createElement("span");
      count.className = "muted t-sm";
      count.textContent = networks + (online || forwarding ? " 条 IP 路由" : " 条保留路由");
      if (checks?.length) {
        count.textContent += " · " + checks.map(({kind, ok, ms}) =>
          kind.toUpperCase() + " " + (ok ? ms + " ms" : ok === false ? "失败" : "未检测")).join(" / ");
      }
      if (!online && name === "UniVPN" && recovery?.retry_at) {
        count.textContent += " · " + new Date(recovery.retry_at * 1000).toLocaleTimeString() + " 起可重试";
      }
      item.append(label, badge, count);
      return item;
    });
    document.getElementById("policy-status").replaceChildren(...items);
  } catch {
    stamp.textContent = "暂时无法获取路由状态";
  }
}

api.poll(refresh, 20000);
