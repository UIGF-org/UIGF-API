const GAME_LABELS = {
  genshin: "原神",
  starrail: "崩坏：星穹铁道",
  zzz: "绝区零",
};

const STATUS_LABELS = {
  queued: "等待中",
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  skipped_locked: "锁定跳过",
};

const state = {
  games: [],
  jobs: new Map(),
  cursor: null,
  activeFilters: {},
};

const $ = (selector) => document.querySelector(selector);

function gameLabel(game) {
  return GAME_LABELS[game] || game;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function formatDuration(milliseconds) {
  if (milliseconds === null || milliseconds === undefined) return "—";
  if (milliseconds < 1000) return `${Math.round(milliseconds)} ms`;
  return `${(milliseconds / 1000).toFixed(1)} s`;
}

function showNotice(message) {
  const notice = $("#notice");
  notice.textContent = message;
  notice.hidden = !message;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { Accept: "application/json" },
    ...options,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || `请求失败（${response.status}）`);
  }
  return payload;
}

function renderGameCards() {
  const grid = $("#game-grid");
  grid.replaceChildren();
  for (const game of state.games) {
    const currentJob = [...state.jobs.values()].find(
      (job) => job.game === game.name && ["queued", "running"].includes(job.status),
    );
    const card = document.createElement("article");
    card.className = `game-card${currentJob ? " is-running" : ""}`;
    const head = document.createElement("div");
    head.className = "game-card-head";
    const name = document.createElement("strong");
    name.className = "game-name";
    name.textContent = gameLabel(game.name);
    const stateText = document.createElement("span");
    stateText.className = `game-state${currentJob ? " running" : ""}`;
    stateText.textContent = currentJob ? STATUS_LABELS[currentJob.status] : "准备就绪";
    head.append(name, stateText);
    const button = document.createElement("button");
    button.className = "button button-primary";
    button.type = "button";
    button.textContent = currentJob ? "刷新进行中" : "开始刷新";
    button.disabled = Boolean(currentJob);
    button.addEventListener("click", () => openConfirm(game.name));
    card.append(head, button);
    grid.append(card);
  }
  $("#running-count").textContent = [...state.jobs.values()].filter(
    (job) => ["queued", "running"].includes(job.status),
  ).length;
}

function statusPill(status) {
  const pill = document.createElement("span");
  pill.className = `status-pill ${status}`;
  pill.textContent = STATUS_LABELS[status] || status;
  return pill;
}

function renderLogs(items, append = false) {
  const tbody = $("#log-rows");
  if (!append) tbody.replaceChildren();
  if (!items.length && !append) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.className = "empty";
    cell.textContent = "暂无匹配日志";
    row.append(cell);
    tbody.append(row);
  }
  for (const job of items) {
    state.jobs.set(job.job_id, job);
    const row = document.createElement("tr");
    const gameCell = document.createElement("td");
    gameCell.textContent = gameLabel(job.game);
    const statusCell = document.createElement("td");
    statusCell.append(statusPill(job.status));
    const timeCell = document.createElement("td");
    timeCell.textContent = formatTime(job.started_at || job.created_at);
    const durationCell = document.createElement("td");
    durationCell.textContent = formatDuration(job.duration_ms);
    const countCell = document.createElement("td");
    countCell.textContent = job.item_count ?? "—";
    const resultCell = document.createElement("td");
    resultCell.className = "result-cell";
    resultCell.title = job.error_summary || "点击查看详情";
    resultCell.textContent = job.error_summary || (job.status === "succeeded" ? "更新完成" : "点击查看详情");
    resultCell.addEventListener("click", () => openDetail(job));
    row.append(gameCell, statusCell, timeCell, durationCell, countCell, resultCell);
    tbody.append(row);
  }
  $("#log-count").textContent = items.length ? `显示 ${items.length} 条` : "—";
  renderGameCards();
  updateSuccessSummary(items);
}

function updateSuccessSummary(items) {
  const latest = items.find((job) => job.status === "succeeded");
  $("#success-count").textContent = latest ? formatTime(latest.finished_at) : "—";
}

function queryFromFilters() {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(state.activeFilters)) {
    if (value) params.set(key, value);
  }
  params.set("limit", "50");
  return params.toString();
}

async function loadLogs({ append = false } = {}) {
  try {
    const params = queryFromFilters();
    const cursorParam = append && state.cursor !== null ? `&cursor=${encodeURIComponent(state.cursor)}` : "";
    const payload = await api(`/admin/api/refresh/logs?${params}${cursorParam}`);
    state.cursor = payload.next_cursor;
    $("#next-page").disabled = !state.cursor;
    renderLogs(payload.items || [], append);
    $("#last-updated").textContent = `更新于 ${formatTime(new Date().toISOString())}`;
    showNotice("");
  } catch (error) {
    showNotice(error.message);
  }
}

function applyFilters() {
  state.activeFilters = {
    game: $("#filter-game").value,
    status: $("#filter-status").value,
    from: $("#filter-from").value ? new Date($("#filter-from").value).toISOString() : "",
    to: $("#filter-to").value ? new Date($("#filter-to").value).toISOString() : "",
  };
  state.cursor = null;
  loadLogs();
}

function openConfirm(game) {
  const dialog = $("#confirm-dialog");
  $("#confirm-title").textContent = `确认刷新${gameLabel(game)}？`;
  $("#confirm-copy").textContent = "刷新会抓取上游数据并更新本地字典。运行期间同一游戏无法再次提交。";
  const submit = $("#confirm-submit");
  const handler = async (event) => {
    if (event.submitter?.value !== "confirm") return;
    event.preventDefault();
    submit.disabled = true;
    try {
      const job = await api(`/admin/api/refresh/${encodeURIComponent(game)}`, { method: "POST" });
      state.jobs.set(job.job_id, job);
      dialog.close();
      renderGameCards();
      await watchJob(job.job_id);
    } catch (error) {
      showNotice(error.message);
    } finally {
      submit.disabled = false;
    }
  };
  dialog.querySelector("form").onsubmit = handler;
  dialog.showModal();
}

async function watchJob(jobId) {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    try {
      const job = await api(`/admin/api/refresh/${encodeURIComponent(jobId)}`);
      state.jobs.set(job.job_id, job);
      renderGameCards();
      if (!["queued", "running"].includes(job.status)) {
        await loadLogs();
        return;
      }
    } catch (error) {
      showNotice(error.message);
      return;
    }
  }
}

function openDetail(job) {
  const fields = $("#detail-fields");
  fields.replaceChildren();
  const values = [
    ["游戏", gameLabel(job.game)],
    ["状态", STATUS_LABELS[job.status] || job.status],
    ["任务 ID", job.job_id],
    ["创建时间", formatTime(job.created_at)],
    ["开始时间", formatTime(job.started_at)],
    ["结束时间", formatTime(job.finished_at)],
    ["耗时", formatDuration(job.duration_ms)],
    ["更新条目", job.item_count ?? "—"],
    ["缓存处理", job.cache_invalidated === null ? "—" : job.cache_invalidated ? "已刷新" : "未刷新"],
    ["错误摘要", job.error_summary || "—"],
  ];
  for (const [label, value] of values) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    fields.append(dt, dd);
  }
  $("#detail-dialog").showModal();
}

async function loadGames() {
  const payload = await api("/admin/api/games");
  state.games = payload.games || [];
  $("#log-retention").textContent = `${payload.retention_days || 15} 天`;
  const select = $("#filter-game");
  for (const game of state.games) {
    const option = document.createElement("option");
    option.value = game.name;
    option.textContent = gameLabel(game.name);
    select.append(option);
  }
  renderGameCards();
}

async function start() {
  $("#apply-filters").addEventListener("click", applyFilters);
  $("#reload-logs").addEventListener("click", () => {
    state.cursor = null;
    loadLogs();
  });
  $("#next-page").addEventListener("click", () => loadLogs({ append: true }));
  $("#detail-close").addEventListener("click", () => $("#detail-dialog").close());
  try {
    await loadGames();
    await loadLogs();
  } catch (error) {
    showNotice(error.message);
  }
}

start();
