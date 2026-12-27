const FALLBACK_LABELS = {
  genshin: "原神",
  ugc: "千星奇遇",
  starrail: "崩坏：星穹铁道",
  zzz: "绝区零",
};

const FALLBACK_CODES = {
  genshin: "GENSHIN",
  ugc: "THOUSAND STARS",
  starrail: "STAR RAIL",
  zzz: "ZENLESS",
};

const $ = (selector) => document.querySelector(selector);

function formatCount(value) {
  if (value === null || value === undefined) return "暂无数据";
  return new Intl.NumberFormat("zh-CN").format(value);
}

function formatTime(value) {
  if (!value) return "暂无记录";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function renderCatalog(games) {
  const grid = $("#catalog-grid");
  grid.replaceChildren();
  for (const game of games) {
    const card = document.createElement("article");
    card.className = "catalog-card";

    const head = document.createElement("div");
    head.className = "catalog-card-head";
    const code = document.createElement("span");
    code.className = "catalog-code";
    code.textContent = FALLBACK_CODES[game.name] || game.name.toUpperCase();
    const badge = document.createElement("span");
    badge.className = "catalog-badge";
    badge.textContent = "已收录";
    head.append(code, badge);

    const name = document.createElement("h3");
    name.textContent = game.label || FALLBACK_LABELS[game.name] || game.name;

    const count = document.createElement("strong");
    count.className = "catalog-count";
    count.textContent = formatCount(game.item_count);

    const countLabel = document.createElement("span");
    countLabel.className = "catalog-count-label";
    countLabel.textContent = "条独立 item_id 记录";

    const time = document.createElement("p");
    time.className = "catalog-time";
    time.textContent = `最后更新 ${formatTime(game.updated_at)}`;

    const link = document.createElement("a");
    link.className = "catalog-link";
    link.href = game.dictionary_url || `/dict/${encodeURIComponent(game.name)}/all.json`;
    link.textContent = "下载 all.json →";

    card.append(head, name, count, countLabel, time, link);
    grid.append(card);
  }
}

function updateDocsLinks(docsUrl) {
  if (!docsUrl) return;
  document.querySelectorAll("[data-docs-link]").forEach((link) => {
    link.href = docsUrl;
  });
}

async function loadCatalog() {
  const response = await fetch("/stats", { headers: { Accept: "application/json" } });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || `统计读取失败（${response.status}）`);
  }
  const games = Array.isArray(payload.games) ? payload.games : [];
  updateDocsLinks(payload.docs_url);
  renderCatalog(games);
  $("#catalog-status").textContent = `共 ${games.length} 个数据包`;
  $("#footer-updated").textContent = `统计读取于 ${formatTime(new Date().toISOString())}`;
}

loadCatalog().catch((error) => {
  const grid = $("#catalog-grid");
  grid.replaceChildren();
  const message = document.createElement("p");
  message.className = "loading-card is-error";
  message.textContent = error.message || "统计暂时无法读取，请稍后重试。";
  grid.append(message);
  $("#catalog-status").textContent = "暂时不可用";
});
