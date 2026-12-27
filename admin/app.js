const GAME_LABELS = {
  genshin: "原神",
  ugc: "千星奇遇",
  genshinfull: "原神 + 千星奇遇",
  starrail: "崩坏：星穹铁道",
  zzz: "绝区零",
};

const GAME_CODES = {
  genshin: "GENSHIN",
  ugc: "THOUSAND STARS",
  starrail: "STAR RAIL",
  zzz: "ZENLESS",
};

const GAME_DESCRIPTIONS = {
  genshin: "刷新原神本体与千星奇遇源数据",
  starrail: "更新角色、光锥和本地化文本",
  zzz: "更新角色、武器和本地化文本",
};

const REFRESHABLE_GAME_NAMES = new Set(["genshin", "starrail", "zzz"]);

const STATUS_LABELS = {
  queued: "等待中",
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  skipped_locked: "锁定跳过",
  unknown: "结果未知",
};

const state = {
  games: [],
  catalog: [],
  jobs: new Map(),
  cursor: null,
  activeFilters: {},
  displayedJobs: [],
  watchers: new Set(),
  logsRequestId: 0,
  logsLoading: false,
  catalogRequestId: 0,
};

const $ = (selector) => document.querySelector(selector);

function gameLabel(game) {
  return GAME_LABELS[game] || game;
}

function isRefreshableGame(game) {
  return game?.refreshable === true || (
    game?.refreshable === undefined && REFRESHABLE_GAME_NAMES.has(game?.name)
  );
}

function formatTime(value) {
  if (!value) return "未记录";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function formatDuration(milliseconds) {
  if (milliseconds === null || milliseconds === undefined) return "未记录";
  if (milliseconds < 1000) return `${Math.round(milliseconds)} ms`;
  return `${(milliseconds / 1000).toFixed(1)} s`;
}

function showNotice(message) {
  const notice = $("#notice");
  notice.textContent = message;
  notice.hidden = !message;
}

function renderCatalog(games = state.catalog) {
  const grid = $("#catalog-grid");
  if (!grid) return;
  grid.replaceChildren();
  if (!games.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "暂无数据收录信息";
    grid.append(empty);
    return;
  }
  for (const game of games) {
    const card = document.createElement("article");
    card.className = "catalog-card";

    const head = document.createElement("div");
    head.className = "catalog-card-head";
    const code = document.createElement("span");
    code.className = "catalog-card-code";
    code.textContent = GAME_CODES[game.name] || game.name.toUpperCase();
    const badge = document.createElement("span");
    badge.className = "catalog-card-badge";
    badge.textContent = "已收录";
    head.append(code, badge);

    const name = document.createElement("strong");
    name.className = "catalog-card-name";
    name.textContent = game.label || gameLabel(game.name);

    const count = document.createElement("strong");
    count.className = "catalog-card-count";
    count.textContent = game.item_count === null || game.item_count === undefined
      ? "暂无数据"
      : new Intl.NumberFormat("zh-CN").format(game.item_count);

    const countLabel = document.createElement("span");
    countLabel.className = "catalog-card-count-label";
    countLabel.textContent = "条独立 item_id 记录";

    const updated = document.createElement("span");
    updated.className = "catalog-card-updated";
    updated.textContent = `最后更新 ${game.updated_at ? formatTime(game.updated_at) : "暂无记录"}`;

    const link = document.createElement("a");
    link.className = "catalog-card-link";
    link.href = game.dictionary_url || `/dict/${encodeURIComponent(game.name)}/all.json`;
    link.textContent = "下载 all.json →";

    card.append(head, name, count, countLabel, updated, link);
    grid.append(card);
  }
}

async function loadCatalog() {
  const grid = $("#catalog-grid");
  const requestId = ++state.catalogRequestId;
  try {
    const payload = await api("/stats");
    if (requestId !== state.catalogRequestId) return;
    state.catalog = Array.isArray(payload.games) ? payload.games : [];
    renderCatalog();
  } catch (error) {
    if (requestId !== state.catalogRequestId) return;
    if (!grid) return;
    grid.replaceChildren();
    const notice = document.createElement("p");
    notice.className = "empty catalog-error";
    notice.textContent = error.message || "统计暂时无法读取";
    grid.append(notice);
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { Accept: "application/json" },
    ...options,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.detail || `请求失败（${response.status}）`);
    error.status = response.status;
    throw error;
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
    const identity = document.createElement("div");
    const kicker = document.createElement("span");
    kicker.className = "game-card-kicker";
    kicker.textContent = GAME_CODES[game.name] || game.name.toUpperCase();
    const name = document.createElement("strong");
    name.className = "game-name";
    name.textContent = gameLabel(game.name);
    identity.append(kicker, name);
    const stateText = document.createElement("span");
    stateText.className = `game-state${currentJob ? " running" : ""}`;
    stateText.textContent = currentJob ? STATUS_LABELS[currentJob.status] : "准备就绪";
    head.append(identity, stateText);
    const meta = document.createElement("p");
    meta.className = "game-card-meta";
    meta.textContent = GAME_DESCRIPTIONS[game.name] || "执行数据刷新任务";
    const button = document.createElement("button");
    button.className = "button button-primary";
    button.type = "button";
    button.textContent = currentJob ? "刷新进行中" : "开始刷新";
    button.disabled = Boolean(currentJob);
    button.addEventListener("click", () => openConfirm(game.name));
    card.append(head, meta, button);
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
  if (!append) {
    tbody.replaceChildren();
    state.displayedJobs = [];
  }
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
    state.displayedJobs.push(job);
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
    countCell.textContent = job.item_count ?? "未记录";
    const resultCell = document.createElement("td");
    resultCell.className = "result-cell";
    const detailButton = document.createElement("button");
    detailButton.type = "button";
    detailButton.className = "result-detail-button";
    detailButton.title = job.error_summary || "点击查看详情";
    detailButton.textContent = job.error_summary || (job.status === "succeeded" ? "更新完成" : "点击查看详情");
    detailButton.addEventListener("click", () => openDetail(job));
    resultCell.append(detailButton);
    row.append(gameCell, statusCell, timeCell, durationCell, countCell, resultCell);
    tbody.append(row);
  }
  $("#log-count").textContent = state.displayedJobs.length ? `显示 ${state.displayedJobs.length} 条` : "暂无记录";
  renderGameCards();
  for (const job of state.displayedJobs) {
    if (["queued", "running"].includes(job.status)) startWatching(job.job_id);
  }
  updateSuccessSummary(state.displayedJobs);
}

function updateSuccessSummary(items) {
  const latest = items
    .filter((job) => job.status === "succeeded" && job.finished_at)
    .reduce((current, job) => {
      if (!current) return job;
      return new Date(job.finished_at) > new Date(current.finished_at) ? job : current;
    }, null);
  $("#success-count").textContent = latest ? formatTime(latest.finished_at) : "暂无记录";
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
  if (state.logsLoading) return;
  state.logsLoading = true;
  if (!append) $("#next-page").disabled = true;
  const requestId = ++state.logsRequestId;
  try {
    const params = queryFromFilters();
    const cursorParam = append && state.cursor !== null ? `&cursor=${encodeURIComponent(state.cursor)}` : "";
    const payload = await api(`/admin/api/refresh/logs?${params}${cursorParam}`);
    if (requestId !== state.logsRequestId) return;
    state.cursor = payload.next_cursor;
    $("#next-page").disabled = !state.cursor;
    renderLogs(payload.items || [], append);
    $("#last-updated").textContent = `更新于 ${formatTime(new Date().toISOString())}`;
    showNotice("");
  } catch (error) {
    if (requestId === state.logsRequestId) showNotice(error.message);
  } finally {
    if (requestId === state.logsRequestId) {
      state.logsLoading = false;
      $("#next-page").disabled = !state.cursor;
    }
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
  $("#confirm-copy").textContent = game === "genshin"
    ? "本次刷新会抓取一次上游数据，并更新 genshin 与 ugc 两套源字典。genshinfull 会在请求时组合。运行期间无法再次提交原神刷新。"
    : "刷新会抓取上游数据并更新本地字典。运行期间同一游戏无法再次提交。";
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
      startWatching(job.job_id);
    } catch (error) {
      showNotice(error.message);
    } finally {
      submit.disabled = false;
    }
  };
  dialog.querySelector("form").onsubmit = handler;
  dialog.showModal();
}

function startWatching(jobId) {
  if (state.watchers.has(jobId)) return;
  state.watchers.add(jobId);
  void watchJob(jobId);
}

async function watchJob(jobId) {
  let failures = 0;
  try {
    for (;;) {
      await new Promise((resolve) => setTimeout(resolve, failures ? Math.min(1000 * 2 ** failures, 10000) : 1200));
      try {
        const job = await api(`/admin/api/refresh/${encodeURIComponent(jobId)}`);
        failures = 0;
        state.jobs.set(job.job_id, job);
        renderGameCards();
        if (!["queued", "running"].includes(job.status)) {
          await Promise.all([loadLogs(), loadCatalog()]);
          return;
        }
      } catch (error) {
        if (error.status === 404) {
          state.jobs.delete(jobId);
          renderGameCards();
          showNotice(error.message);
          return;
        }
        failures += 1;
        showNotice(`状态查询暂时失败，正在重试（第 ${failures} 次）`);
      }
    }
  } finally {
    state.watchers.delete(jobId);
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
    ["更新条目", job.item_count ?? "未记录"],
    ["分包条目", job.package_item_counts ? JSON.stringify(job.package_item_counts) : "未记录"],
    ["缓存处理", job.cache_invalidated === null ? "未记录" : job.cache_invalidated ? "已刷新" : "未刷新"],
    ["错误摘要", job.error_summary || "无"],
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
  state.games = (payload.games || []).filter(isRefreshableGame);
  const retentionDays = payload.retention_days || 15;
  $("#log-retention").textContent = `${retentionDays} 天`;
  $("#context-retention").textContent = `${retentionDays} 天`;
  const select = $("#filter-game");
  const logGames = new Set([
    ...Object.keys(GAME_LABELS),
    ...(payload.games || []).map((game) => game.name),
  ]);
  for (const game of logGames) {
    const option = document.createElement("option");
    option.value = game;
    option.textContent = gameLabel(game);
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
  const results = await Promise.allSettled([loadGames(), loadLogs(), loadCatalog()]);
  const failure = results.find((result) => result.status === "rejected");
  if (failure) showNotice(failure.reason?.message || "初始化失败");
}

start();
