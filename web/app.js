/* Quick小A — front-end controller */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    view: "run",
    system: null,
    settings: null,
    settingsLoaded: false,
    update: null,
    updatePoll: null,
    file: null,
    templates: [],
    models: (() => {
      try {
        const cached = JSON.parse(localStorage.getItem("qxiao-models") || "[]");
        return Array.isArray(cached) ? cached : [];
      } catch {
        return [];
      }
    })(),
    tasks: [],
    taskFilter: "all",
    taskSearch: "",
    listPoll: null,
    listLoading: false,
    uploading: false,
    starting: false,
    networkInterfaces: [],
    networkSelected: null,
    agent: {
      conversations: [],
      current: null,
      skills: [],
      pollTimer: null,
      sending: false,
      loaded: false,
      attachments: [],
      uploading: false,
    },
    detail: {
      id: null,
      task: null,
      tab: "results",
      offset: 0,
      limit: 100,
      maxRows: 800,
      total: 0,
      rows: [],
      columns: [],
      fields: [],
      statusColumnB: "",
      search: "",
      poll: null,
      errors: [],
      errorsLoaded: false,
      resultsLoaded: false,
      loadingResults: false,
    },
  };

  const SVG = (name, cls = "") => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;
  const escapeHtml = (value) =>
    String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  const fmtNumber = (value) => new Intl.NumberFormat("zh-CN").format(Number(value) || 0);
  const fmtDate = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const fmtTime = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  };
  const fmtSize = (bytes) => {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  };
  const fmtDuration = (seconds) => {
    const n = Number(seconds) || 0;
    if (n < 60) return `${n.toFixed(n < 10 ? 1 : 0)} 秒`;
    const m = Math.floor(n / 60);
    return `${m} 分 ${Math.round(n % 60)} 秒`;
  };
  const truncate = (text, n = 80) => {
    const s = String(text ?? "");
    return s.length > n ? s.slice(0, n) + "…" : s;
  };

  // ── API ────────────────────────────────────────────
  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text || `HTTP ${res.status}` };
    }
    if (!res.ok) {
      const detail = Array.isArray(data.detail)
        ? data.detail.map((d) => d.msg || JSON.stringify(d)).join("；")
        : data.detail || `请求失败（${res.status}）`;
      throw new Error(detail);
    }
    return data;
  }

  // ── Toast ──────────────────────────────────────────
  function toast(message, type = "info", timeout = 3400) {
    const stack = $("toast-stack");
    const icon = type === "ok" ? "check" : type === "err" ? "alert" : type === "warn" ? "alert" : "info";
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.innerHTML = `${SVG(icon)}<div>${escapeHtml(message)}</div>`;
    stack.appendChild(el);
    const remove = () => {
      el.classList.add("leaving");
      setTimeout(() => el.remove(), 220);
    };
    setTimeout(remove, timeout);
    el.addEventListener("click", remove);
  }

  // ── Modal ──────────────────────────────────────────
  function openModal({ title, subtitle = "", body = "", footer = "", wide = false, onMount = null, onClose = null }) {
    const root = $("modal-root");
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `
      <div class="modal ${wide ? "wide" : ""}" role="dialog" aria-modal="true">
        <div class="modal-head">
          <div style="min-width:0">
            <div class="modal-title">${escapeHtml(title)}</div>
            ${subtitle ? `<div class="modal-sub">${escapeHtml(subtitle)}</div>` : ""}
          </div>
          <button class="modal-close" data-close>${SVG("x")}</button>
        </div>
        <div class="modal-body">${body}</div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ""}
      </div>`;
    root.appendChild(backdrop);
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      backdrop.remove();
      document.removeEventListener("keydown", escHandler);
      if (onClose) onClose();
    };
    const escHandler = (event) => {
      if (event.key === "Escape") close();
    };
    document.addEventListener("keydown", escHandler);
    backdrop.addEventListener("click", (event) => {
      if (event.target === backdrop) close();
    });
    backdrop.querySelectorAll("[data-close]").forEach((btn) => btn.addEventListener("click", close));
    if (onMount) onMount(backdrop, close);
    return close;
  }

  function confirmDialog(title, message, confirmLabel = "确认", danger = true) {
    return new Promise((resolve) => {
      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        resolve(value);
      };
      const close = openModal({
        title,
        body: `<div style="font-size:13px;line-height:1.7;color:var(--text-secondary);padding:2px 0 10px">${escapeHtml(message)}</div>`,
        footer: `<button class="btn btn-secondary" data-cancel>取消</button><button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-ok>${escapeHtml(confirmLabel)}</button>`,
        onClose: () => finish(false),
        onMount(root, closeFn) {
          root.querySelector("[data-cancel]").addEventListener("click", () => {
            finish(false);
            closeFn();
          });
          root.querySelector("[data-ok]").addEventListener("click", () => {
            finish(true);
            closeFn();
          });
        },
      });
      void close;
    });
  }

  // ── Theme ──────────────────────────────────────────
  const storedTheme = localStorage.getItem("qxiao-theme");
  const urlTheme = new URLSearchParams(location.search).get("theme");
  function applyTheme(theme) {
    const dark = theme === "dark";
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("qxiao-theme", theme);
    const toggle = $("theme-toggle");
    if (toggle) toggle.innerHTML = SVG(dark ? "sun" : "moon");
  }
  applyTheme(
    urlTheme === "light" || urlTheme === "dark"
      ? urlTheme
      : storedTheme || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
  );
  $("theme-toggle").addEventListener("click", () => {
    applyTheme(document.documentElement.classList.contains("dark") ? "light" : "dark");
  });

  // ── View switching ─────────────────────────────────
  const VIEW_META = {
    run: { crumb: "新建跑批", nav: "run" },
    agent: { crumb: "AI 智能体", nav: "agent" },
    tasks: { crumb: "任务记录", nav: "tasks" },
    templates: { crumb: "模板库", nav: "templates" },
    settings: { crumb: "设置", nav: "settings" },
    task: { crumb: "任务记录 / 任务详情", nav: "tasks" },
  };

  // ── 本页目录（随滚动高亮）───────────────────────────
  const TOC_MAP = {
    run: [
      { id: "quick-pick-card", label: "快速选择" },
      { id: "source-card", label: "上传表格" },
      { id: "prompt-section", label: "提示词" },
      { id: "run-dock", label: "开始跑批" },
    ],
    settings: [
      { id: "settings-api-card", label: "接口配置" },
      { id: "settings-run-card", label: "运行参数" },
      { id: "settings-network-card", label: "网络访问" },
      { id: "settings-template-card", label: "配置模板" },
      { id: "settings-update-card", label: "软件更新" },
    ],
    task: [
      { id: "task-progress-card", label: "运行进度" },
      { id: "task-detail-card", label: "结果与明细" },
    ],
    tasks: [],
    templates: [],
    agent: [],
  };

  function renderToc(view) {
    const items = TOC_MAP[view] || [];
    const show = items.length >= 2;
    $("toc-block").classList.toggle("hidden", !show);
    $("mobile-toc").classList.toggle("hidden", !show);
    if (!show) {
      $("toc-list").innerHTML = "";
      $("mobile-toc").innerHTML = "";
      return;
    }
    const html = items
      .map((item) => `<button class="toc-item" data-toc="${item.id}" type="button">${escapeHtml(item.label)}</button>`)
      .join("");
    $("toc-list").innerHTML = html;
    $("mobile-toc").innerHTML = html;
    document.querySelectorAll(".toc-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = document.getElementById(btn.dataset.toc);
        if (!target) return;
        target.scrollIntoView({ behavior: "smooth", block: "start" });
        setActiveToc(btn.dataset.toc);
      });
    });
    setActiveToc(items[0].id);
  }

  function setActiveToc(id) {
    document.querySelectorAll(".toc-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.toc === id);
    });
  }

  let tocRaf = null;
  function updateTocOnScroll() {
    const items = TOC_MAP[state.view] || [];
    if (items.length < 2) return;
    let active = items[0].id;
    for (const item of items) {
      const el = document.getElementById(item.id);
      if (el && el.getBoundingClientRect().top <= 130) active = item.id;
    }
    if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 4) {
      active = items[items.length - 1].id;
    }
    setActiveToc(active);
  }
  window.addEventListener(
    "scroll",
    () => {
      if (tocRaf) return;
      tocRaf = requestAnimationFrame(() => {
        tocRaf = null;
        updateTocOnScroll();
      });
    },
    { passive: true }
  );

  function switchView(name) {
    if (state.view === "task" && name !== "task") {
      releaseDetailResults();
      state.detail.id = null;
      state.detail.task = null;
    }
    state.view = name;
    document.querySelectorAll(".view").forEach((el) => el.classList.toggle("active", el.id === `view-${name}`));
    document.querySelectorAll(".nav-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.view === VIEW_META[name].nav);
    });
    renderToc(name);
    if (name !== "tasks") stopListPolling();
    if (name !== "task") stopDetailPolling();
    if (name !== "settings") stopUpdatePolling();
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (name === "tasks") loadTasks();
    if (name === "templates") loadTemplates();
    if (name === "agent") enterAgent();
    if (name === "settings") {
      loadUpdateStatus(true);
      startUpdatePolling();
    }
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document.querySelectorAll("[data-go-run]").forEach((btn) => btn.addEventListener("click", () => switchView("run")));
  document.querySelectorAll("[data-go-templates]").forEach((btn) => btn.addEventListener("click", () => switchView("templates")));
  $("open-settings-btn").addEventListener("click", () => switchView("settings"));
  $("task-back").addEventListener("click", () => switchView("tasks"));

  // ── System info ────────────────────────────────────
  async function copyText(text, okMessage) {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMessage, "ok");
    } catch {
      const el = document.createElement("textarea");
      el.value = text;
      document.body.appendChild(el);
      el.select();
      document.execCommand("copy");
      el.remove();
      toast(okMessage, "ok");
    }
  }

  function renderEndpoints(endpoints) {
    const list = $("net-list");
    if (!list) return;
    const items = Array.isArray(endpoints) ? endpoints : [];
    if (!items.length) {
      list.innerHTML = `<div class="net-empty">未检测到可用网卡</div>`;
      return;
    }
    list.innerHTML = items
      .map(
        (item) => `<button class="net-item" type="button" data-url="${escapeHtml(item.url || "")}" title="点击复制 ${escapeHtml(item.url || "")}">
          <span class="net-item-head"><span class="net-item-label">${escapeHtml(item.label || "局域网")}</span><span class="net-item-name">${escapeHtml(item.name || "")}</span></span>
          <span class="net-item-url">${escapeHtml(item.url || "")}</span>
        </button>`
      )
      .join("");
    list.querySelectorAll(".net-item").forEach((btn) => {
      btn.addEventListener("click", () => copyText(btn.dataset.url || "", "地址已复制"));
    });
  }

  async function loadSystem() {
    try {
      const info = await api("/api/system");
      state.system = info;
      renderEndpoints(info.endpoints);
      $("nav-task-count").textContent = String(info.task_count || 0);
    } catch {
      renderEndpoints([]);
    }
  }
  $("net-settings-btn").addEventListener("click", () => {
    switchView("settings");
    setTimeout(() => {
      $("settings-network-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 60);
  });

  // ── 可访问网卡设置 ─────────────────────────────────
  async function loadNetworkInterfaces(silent = false) {
    try {
      const data = await api("/api/network/interfaces");
      state.networkInterfaces = data.interfaces || [];
      state.networkSelected = Array.isArray(data.selected) ? data.selected : [];
      renderNetworkSettings();
      renderEndpoints(data.endpoints);
      return true;
    } catch (err) {
      const list = $("net-pick-list");
      if (list) list.innerHTML = `<div class="field-help">网卡读取失败：${escapeHtml(err.message)}</div>`;
      if (!silent) toast(err.message, "err");
      return false;
    }
  }

  function renderNetworkSettings() {
    const list = $("net-pick-list");
    if (!list) return;
    const items = state.networkInterfaces || [];
    const selected = state.networkSelected || [];
    if (!items.length) {
      list.innerHTML = `<div class="field-help">未检测到可用的网卡</div>`;
      return;
    }
    list.innerHTML = items
      .map((item) => {
        const checked = selected.includes(item.name);
        return `<label class="net-pick-item ${item.is_up ? "" : "off"}">
          <input type="checkbox" data-net-name="${escapeHtml(item.name)}" ${checked ? "checked" : ""} ${item.is_up ? "" : "disabled"}>
          <span class="net-pick-main">
            <span class="net-pick-name">${escapeHtml(item.name)}<span class="chip ${item.kind === "lan" ? "" : "orange"}">${escapeHtml(item.label || "局域网")}</span>${item.is_up ? "" : `<span class="chip">未连接</span>`}</span>
            <span class="net-pick-ip">${escapeHtml(item.ip)}</span>
          </span>
        </label>`;
      })
      .join("");
    list.querySelectorAll("input[data-net-name]").forEach((input) => {
      input.addEventListener("change", () => saveNetworkSelection());
    });
  }

  async function saveNetworkSelection() {
    const list = $("net-pick-list");
    if (!list) return;
    const names = [...list.querySelectorAll("input[data-net-name]:checked")].map((el) => el.dataset.netName);
    state.networkSelected = names;
    try {
      const data = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ ...collectSettings(), network_ips: names }),
      });
      state.settings = data.settings;
      await loadNetworkInterfaces(true);
      toast(names.length ? "已更新可访问网卡" : "已恢复默认局域网地址", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("refresh-network-btn").addEventListener("click", async () => {
    const ok = await loadNetworkInterfaces(false);
    if (ok) toast("网卡列表已刷新", "ok");
  });

  // ── API status pill ────────────────────────────────
  function setApiStatus(kind, text) {
    const pill = $("api-status");
    pill.classList.remove("ok", "bad");
    if (kind) pill.classList.add(kind);
    $("api-status-text").textContent = text;
  }

  // ── Switches ───────────────────────────────────────
  function bindSwitch(el, onChange = null) {
    const toggle = () => {
      el.classList.toggle("on");
      const on = el.classList.contains("on");
      el.setAttribute("aria-checked", on ? "true" : "false");
      if (onChange) onChange(on);
    };
    el.addEventListener("click", toggle);
    el.addEventListener("keydown", (event) => {
      if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        toggle();
      }
    });
  }
  bindSwitch($("json-switch"), () => scheduleSettingsSave());
  bindSwitch($("dual-model-switch"), () => syncDualUI());
  bindSwitch($("auto-update-switch"), () => {
    scheduleSettingsSave();
    renderUpdateStatus();
    if (isAutoUpdateOn()) setTimeout(() => loadUpdateStatus(true), 1200);
  });
  const isAutoUpdateOn = () => $("auto-update-switch").classList.contains("on");
  const setAutoUpdateOn = (on) => {
    const sw = $("auto-update-switch");
    if (!sw) return;
    sw.classList.toggle("on", !!on);
    sw.setAttribute("aria-checked", on ? "true" : "false");
  };
  const isJsonOn = () => $("json-switch").classList.contains("on");
  const setJsonOn = (on) => {
    $("json-switch").classList.toggle("on", !!on);
    $("json-switch").setAttribute("aria-checked", on ? "true" : "false");
  };
  const setDualOn = (on) => {
    const sw = $("dual-model-switch");
    if (!sw) return;
    sw.classList.toggle("on", !!on);
    sw.setAttribute("aria-checked", on ? "true" : "false");
  };

  $("toggle-key").addEventListener("click", () => {
    const input = $("api-key");
    const showing = input.type === "text";
    input.type = showing ? "password" : "text";
    $("toggle-key").innerHTML = SVG(showing ? "eye" : "eye-off");
  });

  // ── Run helpers ────────────────────────────────────
  const EXTENSIONS = [".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"];
  const delimiterName = (d) => ({ ",": "逗号", "\t": "制表符", ";": "分号", "|": "竖线", "^": "脱字符" }[d] || d || "自动");
  const statusInfo = (task) => {
    const status = task.status || "pending";
    if (status === "processing" && task.stage === "parsing") return { cls: "processing", label: "解析文件" };
    if (status === "processing" && task.stage === "finalizing") return { cls: "processing", label: "生成结果" };
    return {
      pending: { cls: "pending", label: "排队中" },
      processing: { cls: "processing", label: "运行中" },
      paused: { cls: "paused", label: "已暂停" },
      completed: { cls: "completed", label: "已完成" },
      error: { cls: "error", label: "失败" },
      stopped: { cls: "stopped", label: "已停止" },
      interrupted: { cls: "interrupted", label: "已中断" },
    }[status] || { cls: "", label: status };
  };
  const isActiveTask = (task) => ["pending", "processing", "paused"].includes(task?.status);
  const stageLabel = (stage) =>
    ({ queued: "排队中", parsing: "解析文件", requesting: "调用模型", finalizing: "生成结果", done: "已结束" }[stage] || stage || "—");

  const runModelValue = () => $("run-model-select")?.value.trim() || "";

  function modelOptions() {
    const models = [];
    const add = (value) => {
      const model = String(value || "").trim();
      if (model && !models.includes(model)) models.push(model);
    };
    const settings = collectSettings();
    add(settings.model);
    add(settings.second_model);
    state.models.forEach(add);
    state.templates.forEach((t) => {
      add(t.model);
      add(t.second_model);
    });
    return models;
  }

  function renderRunModelSelect(preferred = null) {
    const select = $("run-model-select");
    if (!select) return;
    const models = modelOptions();
    const settings = collectSettings();
    const current = preferred ?? select.value;
    select.innerHTML = models.length
      ? models.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("")
      : `<option value="">请先在设置中配置模型</option>`;
    if (current && models.includes(current)) select.value = current;
    else if (settings.model && models.includes(settings.model)) select.value = settings.model;
    else if (models.length) select.value = models[0];
    else select.value = "";
  }

  const isDualOn = () => $("dual-model-switch")?.classList.contains("on") || false;
  const runSecondModelValue = () => $("run-second-model-select")?.value.trim() || "";

  function renderRunSecondModelSelect(preferred = null) {
    const select = $("run-second-model-select");
    if (!select) return;
    const models = modelOptions();
    const settings = collectSettings();
    const first = runModelValue() || settings.model;
    const pool = models.filter((m) => m !== first);
    const current = preferred ?? select.value;
    select.innerHTML = pool.length
      ? pool.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("")
      : `<option value="">请先在设置中配置第二个模型</option>`;
    if (current && pool.includes(current)) select.value = current;
    else if (settings.second_model && pool.includes(settings.second_model)) select.value = settings.second_model;
    else if (pool.length) select.value = pool[0];
    else select.value = "";
  }

  function syncDualUI() {
    const on = isDualOn();
    $("dual-model-field")?.classList.toggle("hidden", !on);
    if (on) renderRunSecondModelSelect();
    updateDock();
  }

  function renderRunTemplateSelect() {
    const select = $("run-template-select");
    if (!select) return;
    const current = select.value;
    select.innerHTML =
      `<option value="">不使用模板（手动填写）</option>` +
      state.templates.map((t) => `<option value="${t.id}">${escapeHtml(t.name || "未命名模板")}</option>`).join("");
    if (state.templates.some((t) => t.id === current)) select.value = current;
  }

  function applyRunTemplate(template) {
    if (!template) return;
    $("prompt").value = template.prompt || "";
    $("expected-fields").value = Array.isArray(template.expected_fields)
      ? template.expected_fields.join(", ")
      : template.expected_fields || "";
    if (template.model) renderRunModelSelect(template.model);
    if (template.dual_model_enabled && template.second_model) {
      setDualOn(true);
      renderRunSecondModelSelect(template.second_model);
    }
    syncDualUI();
    updatePromptCount();
    updateDock();
  }

  $("quick-go-settings").addEventListener("click", () => switchView("settings"));
  $("run-template-select").addEventListener("change", () => {
    const id = $("run-template-select").value;
    const template = state.templates.find((t) => t.id === id);
    if (!template) {
      updateDock();
      return;
    }
    applyRunTemplate(template);
    toast(`已应用质检模板「${template.name || "未命名模板"}」`, "ok");
  });
  $("run-model-select").addEventListener("change", () => {
    if (isDualOn()) renderRunSecondModelSelect();
    updateDock();
  });
  $("run-second-model-select").addEventListener("change", () => updateDock());

  function resetFileUI() {
    state.file = null;
    $("dropzone").classList.remove("hidden");
    $("file-block").classList.add("hidden");
    $("file-chip").textContent = "等待上传";
    $("file-chip").className = "chip";
    $("file-input").value = "";
    $("warn-list").innerHTML = "";
    $("column-chips").innerHTML = "";
    $("column-count").textContent = "0";
    $("preview-table-wrap").innerHTML = "";
    $("parse-bar").classList.add("hidden");
    $("parse-toggle-btn").textContent = "解析设置";
    $("header-mode-select").value = "auto";
    $("header-row-input").value = "";
    $("encoding-select").value = "";
    $("delimiter-select").value = "";
    updateDock();
  }

  function updateDock() {
    const hasFile = !!state.file;
    const prompt = $("prompt").value.trim();
    const settings = collectSettings();
    const model = runModelValue() || settings.model;
    const dual = isDualOn();
    const second = dual ? runSecondModelValue() : "";
    const ready = hasFile && prompt && settings.api_key && model && (!dual || second) && !state.uploading && !state.starting;
    $("start-btn").disabled = !ready;
    if (hasFile) {
      $("dock-title").textContent = state.file.file_name || "已选择文件";
      const bits = [
        `${fmtNumber(state.file.total_rows)} 行 × ${Number(state.file.columns?.length || 0)} 列`,
        dual ? `双模型 ${model} + ${second || "未选择"}` : model ? `模型 ${model}` : "未配置模型",
        `并发 ${settings.concurrency}`,
      ];
      $("dock-sub").innerHTML = bits.map((b) => `<span>${escapeHtml(b)}</span>`).join("");
    } else {
      $("dock-title").textContent = "尚未选择文件";
      $("dock-sub").innerHTML = "<span>上传表格后即可开始</span>";
    }
  }

  $("prompt").addEventListener("input", updateDock);

  // ── Upload ─────────────────────────────────────────
  const dropzone = $("dropzone");
  const fileInput = $("file-input");
  const openFilePicker = () => {
    if (state.uploading) return;
    fileInput.value = "";
    fileInput.click();
  };
  dropzone.addEventListener("click", openFilePicker);
  dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openFilePicker();
    }
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files[0]) handleFile(fileInput.files[0]);
  });
  ["dragenter", "dragover"].forEach((evt) =>
    dropzone.addEventListener(evt, (event) => {
      event.preventDefault();
      dropzone.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    dropzone.addEventListener(evt, (event) => {
      event.preventDefault();
      dropzone.classList.remove("dragover");
    })
  );
  dropzone.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (file) handleFile(file);
  });
  $("change-file-btn").addEventListener("click", openFilePicker);
  $("remove-file-btn").addEventListener("click", () => resetFileUI());
  $("parse-toggle-btn").addEventListener("click", () => {
    const bar = $("parse-bar");
    const show = bar.classList.contains("hidden");
    bar.classList.toggle("hidden", !show);
    $("parse-toggle-btn").textContent = show ? "收起解析设置" : "解析设置";
  });

  function handleFile(file) {
    const name = file.name || "";
    const dot = name.lastIndexOf(".");
    const ext = dot >= 0 ? name.slice(dot).toLowerCase() : "";
    if (!EXTENSIONS.includes(ext)) {
      toast("不支持该文件格式，请上传 CSV、Excel 或 ODS 文件", "err");
      return;
    }
    if (file.size > 300 * 1024 * 1024) {
      toast("文件超过 300MB 限制", "err");
      return;
    }
    if (state.uploading) return;
    state.uploading = true;
    $("file-block").classList.add("hidden");
    $("upload-progress").classList.add("show");
    $("upload-fill").style.width = "0%";
    $("upload-label").textContent = `正在上传 ${name}…`;
    dropzone.style.pointerEvents = "none";

    const form = new FormData();
    form.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const pct = Math.round((event.loaded / event.total) * 100);
      $("upload-fill").style.width = `${pct}%`;
      $("upload-label").textContent = `正在上传 ${pct}% · 上传完成后自动解析`;
    };
    xhr.onload = () => {
      state.uploading = false;
      dropzone.style.pointerEvents = "";
      $("upload-progress").classList.remove("show");
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = { detail: xhr.responseText };
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        applyFileMeta(data);
        toast(`已解析 ${fmtNumber(data.total_rows)} 行数据`, "ok");
      } else {
        resetFileUI();
        toast(data.detail || `上传失败（${xhr.status}）`, "err", 5200);
      }
    };
    xhr.onerror = () => {
      state.uploading = false;
      dropzone.style.pointerEvents = "";
      $("upload-progress").classList.remove("show");
      resetFileUI();
      toast("上传失败，请检查服务是否仍在运行", "err");
    };
    xhr.send(form);
  }

  function applyFileMeta(meta) {
    const previousName = state.file?.file_name;
    state.file = {
      ...meta,
      file_name: meta.file_name || previousName || "未命名文件",
    };
    $("dropzone").classList.add("hidden");
    $("file-block").classList.remove("hidden");
    $("file-chip").textContent = "已解析";
    $("file-chip").className = "chip green";
    $("parse-bar").classList.add("hidden");
    $("parse-toggle-btn").textContent = "解析设置";
    renderFile();
    renderPreview();
    renderColumns();
    renderWarnings();
    syncParseForm();
    updateDock();
  }

  function renderFile() {
    const f = state.file;
    if (!f) return;
    $("file-name").textContent = f.file_name;
    const bits = [
      ["sheet", `${String(f.format || "表格").toUpperCase()} · ${(f.sheet_names || []).length || 1} 个工作表`],
      ["table", `${fmtNumber(f.total_rows)} 行 × ${Number(f.columns?.length || 0)} 列`],
      ["cpu", f.encoding ? `编码 ${f.encoding}` : "编码自动"],
      ["link", f.delimiter ? `分隔符 ${delimiterName(f.delimiter)}` : "分隔符自动"],
      ["file", fmtSize(f.size)],
    ];
    $("file-meta").innerHTML = bits
      .map(([icon, text]) => `<span>${SVG(icon)}${escapeHtml(text)}</span>`)
      .join("");
  }

  function syncParseForm() {
    const f = state.file;
    if (!f) return;
    const sheetSelect = $("sheet-select");
    const names = f.sheet_names && f.sheet_names.length ? f.sheet_names : [f.sheet || "数据"];
    sheetSelect.innerHTML = names
      .map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`)
      .join("");
    if (f.sheet) sheetSelect.value = f.sheet;
    if (f.encoding) {
      const option = [...$("encoding-select").options].find((o) => o.value === f.encoding);
      $("encoding-select").value = option ? f.encoding : "";
    }
    if (f.delimiter) {
      const option = [...$("delimiter-select").options].find((o) => o.value === f.delimiter);
      $("delimiter-select").value = option ? f.delimiter : "";
    }
    const noteBits = [
      `${String(f.format || "").toUpperCase() || "表格"}`,
      f.encoding ? `编码 ${f.encoding}` : "编码自动",
      f.delimiter ? `分隔符「${delimiterName(f.delimiter)}」` : "分隔符自动",
      f.header_row ? `表头第 ${f.header_row} 行` : "未使用表头",
      `共 ${fmtNumber(f.total_rows)} 行`,
    ];
    $("parse-note").innerHTML = `${SVG("info")}<span>${escapeHtml(noteBits.join(" · "))}</span>`;
  }

  function renderWarnings() {
    const warnings = state.file?.warnings || [];
    $("warn-list").innerHTML = warnings
      .map((w) => `<div class="warn-item">${SVG("alert")}<span>${escapeHtml(w)}</span></div>`)
      .join("");
  }

  function renderPreview() {
    const f = state.file;
    const wrap = $("preview-table-wrap");
    if (!f || !f.preview || !f.columns?.length) {
      wrap.innerHTML = `<div class="empty-state"><div class="empty-icon">${SVG("table")}</div><div class="empty-title">没有可预览的数据</div></div>`;
      return;
    }
    const columns = f.columns;
    const rows = f.preview;
    const head = `<tr><th class="index">#</th>${columns
      .map((c) => `<th title="${escapeHtml(c)}">${escapeHtml(c)}</th>`)
      .join("")}</tr>`;
    const body = rows
      .map(
        (row, idx) =>
          `<tr><td class="index">${idx + 1}</td>${columns
            .map((c) => `<td title="${escapeHtml(row[c] ?? "")}">${escapeHtml(truncate(row[c] ?? "", 300))}</td>`)
            .join("")}</tr>`
      )
      .join("");
    wrap.innerHTML = `<table class="data"><thead>${head}</thead><tbody>${body}</tbody></table>`;
    $("preview-caption").textContent = `前 ${Math.min(rows.length, 20)} 行 · 共 ${fmtNumber(f.total_rows)} 行 · ${columns.length} 列`;
  }

  function renderColumns() {
    const columns = state.file?.columns || [];
    $("column-count").textContent = String(columns.length);
    $("column-chips").innerHTML = columns
      .map(
        (c) =>
          `<button class="col-chip" type="button" data-field="${escapeHtml(c)}" title="插入 {{${escapeHtml(c)}}}"><span>${escapeHtml(c)}</span>${SVG("plus")}</button>`
      )
      .join("") || `<span class="muted" style="font-size:11.5px">未识别到字段</span>`;
    $("column-chips").querySelectorAll("[data-field]").forEach((btn) => {
      btn.addEventListener("click", () => insertAtCursor($("prompt"), `{{${btn.dataset.field}}}`, true));
    });
  }

  function currentParseOptions() {
    return {
      sheet: $("sheet-select").value || null,
      header_mode: $("header-mode-select").value,
      header_row: $("header-row-input").value ? Number($("header-row-input").value) : null,
      encoding: $("encoding-select").value || null,
      delimiter: $("delimiter-select").value || null,
    };
  }

  let reparseTimer = null;
  function scheduleReparse() {
    if (!state.file) return;
    clearTimeout(reparseTimer);
    reparseTimer = setTimeout(() => reparseFile(true), 420);
  }

  async function reparseFile(silent = false) {
    if (!state.file || state.uploading) return;
    const opts = currentParseOptions();
    const panel = $("preview-panel");
    const overlay = document.createElement("div");
    overlay.className = "spin-overlay";
    overlay.innerHTML = `<span class="spinner"></span>正在重新解析…`;
    panel.appendChild(overlay);
    $("reparse-btn").disabled = true;
    try {
      const meta = await api("/api/preview", {
        method: "POST",
        body: JSON.stringify({
          file_token: state.file.file_token,
          file_name: state.file.file_name,
          ...opts,
        }),
      });
      const fileToken = state.file.file_token;
      const fileName = state.file.file_name;
      const size = state.file.size;
      state.file = { ...meta, file_token: fileToken, file_name: fileName, size };
      renderFile();
      renderPreview();
      renderColumns();
      renderWarnings();
      syncParseForm();
      updateDock();
      if (!silent) toast(`解析完成，共 ${fmtNumber(meta.total_rows)} 行`, "ok");
    } catch (err) {
      toast(err.message, "err", 5000);
    } finally {
      overlay.remove();
      $("reparse-btn").disabled = false;
    }
  }

  $("reparse-btn").addEventListener("click", () => reparseFile(false));
  ["sheet-select", "header-mode-select", "encoding-select", "delimiter-select"].forEach((id) => {
    $(id).addEventListener("change", scheduleReparse);
  });
  $("header-row-input").addEventListener("change", scheduleReparse);

  // ── Prompt tools ───────────────────────────────────
  function insertAtCursor(textarea, text, addSpaces = false) {
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? textarea.value.length;
    const value = textarea.value;
    const insert = addSpaces ? ` ${text} ` : text;
    textarea.value = value.slice(0, start) + insert + value.slice(end);
    textarea.focus();
    textarea.selectionStart = textarea.selectionEnd = start + insert.length;
    textarea.dispatchEvent(new Event("input"));
  }

  const OUTPUT_TEMPLATE = `请严格只输出一个 JSON 对象（不要 Markdown 代码块、不要解释文字）。
JSON 键名使用中文，值只使用字符串、数字、布尔或 null，不要嵌套对象或数组。
每个字段的值必须是纯净的词语或短句，不要添加首尾标点，不要用括号补充说明。
没有信息的字段请填空字符串。

请按以下字段输出：
{
  "结论": "",
  "风险等级": "",
  "命中规则": "",
  "原因": "",
  "建议": "",
  "备注": ""
}`;

  $("insert-template-btn").addEventListener("click", () => {
    const prompt = $("prompt");
    const prefix = prompt.value && !prompt.value.endsWith("\n") ? "\n\n" : "";
    insertAtCursor(prompt, prefix + OUTPUT_TEMPLATE);
    if (!$("expected-fields").value.trim()) {
      $("expected-fields").value = "结论, 风险等级, 命中规则, 原因, 建议, 备注";
    }
    toast("已插入结构化输出模板", "ok");
  });

  $("prompt-template-btn").addEventListener("click", () => {
    if (!state.templates.length) {
      toast("模板库为空，请先在设置中保存模板", "warn");
      return;
    }
    const body = `<div class="prompt-picker">${state.templates
      .map(
        (t) => `<button class="prompt-pick-item" type="button" data-prompt-template="${t.id}">
          <div class="prompt-pick-main">
            <div class="prompt-pick-name">${escapeHtml(t.name || "未命名模板")}</div>
            <div class="prompt-pick-preview">${escapeHtml(truncate(t.prompt || "（该模板没有提示词）", 140))}</div>
          </div>
          <div class="prompt-pick-action">填充</div>
        </button>`
      )
      .join("")}</div>`;
    openModal({
      title: "从模板填充提示词",
      subtitle: "只填充提示词和期望输出字段，不改变当前接口设置。",
      body,
      wide: true,
      onMount(root, closeFn) {
        root.querySelectorAll("[data-prompt-template]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const template = state.templates.find((t) => t.id === btn.dataset.promptTemplate);
            if (!template) return;
            $("prompt").value = template.prompt || "";
            $("expected-fields").value = Array.isArray(template.expected_fields)
              ? template.expected_fields.join(", ")
              : template.expected_fields || "";
            updatePromptCount();
            closeFn();
            toast("提示词已填充", "ok");
          });
        });
      },
    });
  });

  function updatePromptCount() {
    const count = $("prompt").value.length;
    $("prompt-count").textContent = `${fmtNumber(count)} 字`;
    updateDock();
  }
  $("prompt").addEventListener("input", updatePromptCount);
  updatePromptCount();

  // ── 设置：自动保存 ─────────────────────────────────
  let settingsSaveTimer = null;

  function setSaveState(kind, text) {
    const chip = $("settings-saved-chip");
    chip.className = `save-state ${kind}`.trim();
    chip.textContent = text;
  }

  function collectSettings() {
    const num = (id, fallback) => {
      const value = $(id).value;
      return value === "" ? fallback : Number(value);
    };
    return {
      base_url: $("api-url").value.trim() || "https://api.openai.com/v1",
      api_key: $("api-key").value.trim(),
      model: $("model").value.trim(),
      temperature: num("temperature", 0.2),
      max_tokens: $("max-tokens").value === "" ? null : Number($("max-tokens").value),
      response_format_json: isJsonOn(),
      concurrency: num("concurrency", 6),
      retries: num("retries", 2),
      timeout: num("timeout", 120),
      interval: num("interval", 0),
      dual_model_enabled: isDualOn(),
      second_model: runSecondModelValue() || state.settings?.second_model || "",
      agent_model: $("agent-model").value.trim(),
      network_ips: Array.isArray(state.networkSelected)
        ? state.networkSelected
        : state.settings?.network_ips || [],
      auto_update: isAutoUpdateOn(),
    };
  }

  function fillSettingsForm(settings) {
    if (!settings) return;
    $("api-url").value = settings.base_url || "https://api.openai.com/v1";
    $("api-key").value = settings.api_key || "";
    $("model").value = settings.model || "";
    $("agent-model").value = settings.agent_model || "";
    $("temperature").value = settings.temperature ?? 0.2;
    $("max-tokens").value = settings.max_tokens ?? "";
    $("concurrency").value = settings.concurrency ?? 6;
    $("retries").value = settings.retries ?? 2;
    $("timeout").value = settings.timeout ?? 120;
    $("interval").value = settings.interval ?? 0;
    setJsonOn(settings.response_format_json !== false);
    setDualOn(settings.dual_model_enabled === true);
    setAutoUpdateOn(settings.auto_update !== false);
    renderRunModelSelect(settings.model || null);
    renderRunSecondModelSelect(settings.second_model || null);
    syncDualUI();
    updateDock();
  }

  async function saveSettings(silent = true) {
    clearTimeout(settingsSaveTimer);
    setSaveState("saving", "保存中…");
    try {
      const data = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify(collectSettings()),
      });
      state.settings = data.settings;
      state.settingsLoaded = true;
      const configured = !!(data.settings.api_key && data.settings.model);
      setApiStatus("", configured ? "接口已配置" : "接口未配置");
      setSaveState("saved", `已保存 ${fmtTime(new Date().toISOString())}`);
      updateDock();
      if (!silent) toast("设置已保存", "ok");
      return true;
    } catch (err) {
      setSaveState("", "保存失败");
      toast(err.message, "err", 5000);
      return false;
    }
  }

  function scheduleSettingsSave() {
    if (!state.settingsLoaded) return;
    setSaveState("saving", "保存中…");
    clearTimeout(settingsSaveTimer);
    settingsSaveTimer = setTimeout(() => saveSettings(true), 650);
    updateDock();
  }

  async function loadSettings() {
    try {
      const data = await api("/api/settings");
      state.settings = data.settings;
      state.settingsLoaded = true;
      fillSettingsForm(data.settings);
      const configured = !!(data.settings.api_key && data.settings.model);
      setApiStatus("", configured ? "接口已配置" : "接口未配置");
      setSaveState("saved", "已自动保存");
      updateDock();
    } catch (err) {
      state.settingsLoaded = true;
      setSaveState("", "读取失败");
      toast(err.message, "err", 5000);
    }
  }

  ["api-url", "api-key", "model", "concurrency", "retries", "timeout", "interval", "temperature", "max-tokens"].forEach((id) => {
    $(id).addEventListener("input", () => {
      scheduleSettingsSave();
      if (id === "model") {
        renderRunModelSelect($("model").value.trim());
        renderRunSecondModelSelect();
      }
      updateDock();
    });
    $(id).addEventListener("change", () => scheduleSettingsSave());
  });
  $("save-settings-btn").addEventListener("click", () => saveSettings(false));

  // ── 软件更新 ───────────────────────────────────────
  function renderUpdateStatus() {
    const statusEl = $("update-status");
    if (!statusEl) return;
    const info = state.update;
    const autoOn = isAutoUpdateOn();
    const chip = $("update-version-chip");
    if (chip) chip.textContent = "v" + ((info && info.current_version) || "1.0.0");
    const applyBtn = $("update-apply-btn");
    const notesEl = $("update-notes");
    let text = "";
    let canApply = false;
    if (!info) {
      text = "正在读取更新状态…";
    } else if (info.pending) {
      const size = fmtSize(info.pending.size);
      if (info.can_install === false) {
        text = `新版本 v${info.pending.version}${size ? `（${size}）` : ""} 已下载完成；当前为便携版，不支持自动安装，请前往 GitHub Releases 下载新版压缩包替换。`;
        canApply = false;
      } else {
        text = `新版本 v${info.pending.version}${size ? `（${size}）` : ""} 已下载完成，退出程序时将自动静默安装并重新启动。`;
        canApply = true;
      }
    } else if (info.downloading) {
      const pct = Math.max(0, Math.min(100, Math.round(Number(info.progress || 0))));
      text = `正在后台下载 v${info.latest_version || ""}… ${pct}%`;
    } else if (info.checking) {
      text = "正在检查更新…";
    } else if (info.rate_limited_until) {
      text = `更新服务暂时限流，已自动延后检查（约 ${fmtTime(info.rate_limited_until)} 恢复），不影响正常使用。`;
    } else if (info.phase === "error" && info.error) {
      text = info.error;
    } else if (info.has_update) {
      text = `发现新版本 v${info.latest_version}${autoOn ? "，正在准备下载…" : "（自动检查已关闭，可点击“立即检查”下载）"}`;
    } else if (info.last_checked_at) {
      text = `当前已是最新版本（v${info.current_version}），上次检查：${fmtTime(info.last_checked_at)}`;
    } else {
      text = autoOn ? "尚未检查更新，程序会自动检查。" : "自动检查更新已关闭，可点击“立即检查”。";
    }
    statusEl.textContent = text;
    statusEl.classList.toggle("error", !!(info && info.phase === "error"));
    statusEl.classList.toggle("ready", !!(info && info.pending));
    if (applyBtn) {
      applyBtn.classList.toggle("hidden", !canApply);
      applyBtn.disabled = !(info && info.can_install);
      applyBtn.title = info && info.can_install ? "" : "当前运行方式不支持自动安装更新";
    }
    if (notesEl) {
      const notes = info && info.pending ? String(info.notes || "") : "";
      notesEl.textContent = notes;
      notesEl.classList.toggle("hidden", !notes);
    }
  }

  async function loadUpdateStatus(silent = true) {
    try {
      const data = await api("/api/update/status");
      state.update = data.update;
      renderUpdateStatus();
    } catch (err) {
      if (!silent) toast(err.message, "err", 4000);
    }
  }

  function startUpdatePolling() {
    stopUpdatePolling();
    state.updatePoll = setInterval(() => {
      if (state.view === "settings") loadUpdateStatus(true);
    }, 3000);
  }

  function stopUpdatePolling() {
    if (state.updatePoll) {
      clearInterval(state.updatePoll);
      state.updatePoll = null;
    }
  }

  $("update-check-btn").addEventListener("click", async () => {
    const btn = $("update-check-btn");
    if (btn.disabled) return;
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "检查中…";
    try {
      await api("/api/update/check", { method: "POST" });
      toast("已开始检查更新", "ok");
      await loadUpdateStatus(true);
    } catch (err) {
      toast(err.message, "err", 5000);
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });

  $("update-apply-btn").addEventListener("click", async () => {
    const ok = await confirmDialog("安装更新", "程序将立即退出并静默安装更新，安装完成后自动重新启动。是否继续？", "立即安装");
    if (!ok) return;
    try {
      await api("/api/update/apply", { method: "POST" });
      toast("正在退出并安装更新…", "ok");
      const statusEl = $("update-status");
      if (statusEl) statusEl.textContent = "正在退出并安装更新，请稍候…";
    } catch (err) {
      toast(err.message, "err", 5000);
    }
  });

  async function applyTemplate(template) {
    if (!template) return;
    fillSettingsForm({ ...collectSettings(), ...template });
    const saved = await saveSettings(true);
    if (!saved) return;
    $("prompt").value = template.prompt || "";
    $("expected-fields").value = Array.isArray(template.expected_fields)
      ? template.expected_fields.join(", ")
      : template.expected_fields || "";
    $("run-template-select").value = state.templates.some((t) => t.id === template.id) ? template.id : "";
    renderRunModelSelect(template.model || $("model").value.trim());
    if (template.dual_model_enabled && template.second_model) {
      setDualOn(true);
      renderRunSecondModelSelect(template.second_model);
      syncDualUI();
    }
    updatePromptCount();
    switchView("run");
    toast(`已应用模板「${template.name}」`, "ok");
  }

  $("fetch-models-btn").addEventListener("click", async () => {
    const btn = $("fetch-models-btn");
    const settings = collectSettings();
    if (!settings.api_key) return toast("请先填写 API Key", "warn");
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner"></span>获取中`;
    try {
      const data = await api("/api/models", {
        method: "POST",
        body: JSON.stringify({ api_key: settings.api_key, base_url: settings.base_url }),
      });
      const models = data.models || [];
      state.models = models;
      try {
        localStorage.setItem("qxiao-models", JSON.stringify(models));
      } catch {
        /* 存储不可用时忽略 */
      }
      renderRunModelSelect();
      $("model-options").innerHTML = models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
      if (!models.length) {
        toast("接口未返回模型列表，可直接手动填写模型名称", "warn");
        setApiStatus("", "接口已连通");
      } else {
        if (!$("model").value.trim() && models.length === 1) $("model").value = models[0];
        toast(`已获取 ${models.length} 个模型，可在模型框中选择`, "ok");
        setApiStatus("ok", `接口正常 · ${models.length} 个模型`);
      }
      updateDock();
      scheduleSettingsSave();
    } catch (err) {
      setApiStatus("bad", "接口连接失败");
      toast(err.message, "err", 5200);
    } finally {
      btn.disabled = false;
      btn.textContent = "获取模型";
    }
  });

  $("test-api-btn").addEventListener("click", async () => {
    const btn = $("test-api-btn");
    const settings = collectSettings();
    if (!settings.api_key) return toast("请先填写 API Key", "warn");
    if (!settings.model) return toast("请先填写模型名称", "warn");
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner"></span>测试中`;
    try {
      const data = await api("/api/test", {
        method: "POST",
        body: JSON.stringify({ api_key: settings.api_key, base_url: settings.base_url, model: settings.model }),
      });
      setApiStatus("ok", `连接正常 · ${data.latency_ms} ms`);
      toast(`连接成功（${data.latency_ms} ms）：${data.reply || "模型已响应"}`, "ok", 4200);
    } catch (err) {
      setApiStatus("bad", "连接失败");
      toast(err.message, "err", 6000);
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连接";
    }
  });

  // ── Templates ──────────────────────────────────────
  async function loadTemplates() {
    try {
      const data = await api("/api/templates");
      state.templates = data.templates || [];
      $("nav-template-count").textContent = String(state.templates.length);
      renderTemplateSelect();
      renderTemplateCards();
      renderRunTemplateSelect();
      renderRunModelSelect();
    } catch (err) {
      toast(err.message, "err");
      $("template-grid").innerHTML = `<div class="empty-state"><div class="empty-icon">${SVG("alert")}</div><div class="empty-title">模板加载失败</div><div class="empty-sub">${escapeHtml(err.message)}</div></div>`;
    }
  }

  function renderTemplateSelect() {
    const select = $("template-select");
    const current = select.value;
    select.innerHTML =
      `<option value="">选择模板…</option>` +
      state.templates.map((t) => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join("");
    if (state.templates.some((t) => t.id === current)) select.value = current;
  }

  $("apply-template-btn").addEventListener("click", async () => {
    const id = $("template-select").value;
    if (!id) return toast("请先选择一个模板", "warn");
    const template = state.templates.find((t) => t.id === id);
    if (!template) return;
    await applyTemplate(template);
  });

  $("save-template-btn").addEventListener("click", () => {
    const settings = collectSettings();
    if (!settings.api_key || !settings.model) return toast("请先填写 API Key 和模型名称再保存模板", "warn");
    const body = `
      <div class="field">
        <label>模板名称</label>
        <input class="input" id="save-tpl-name" placeholder="例如：工单质检 · GPT-4o" maxlength="80" autofocus>
        <div class="field-help">将保存当前接口、模型、提示词与运行参数（API Key 仅存本机）。</div>
      </div>`;
    const close = openModal({
      title: "保存为模板",
      body,
      footer: `<button class="btn btn-secondary" data-cancel>取消</button><button class="btn btn-primary" id="save-tpl-ok">保存模板</button>`,
      onMount(root, closeFn) {
        root.querySelector("[data-cancel]").addEventListener("click", closeFn);
        root.querySelector("#save-tpl-ok").addEventListener("click", async () => {
          const name = root.querySelector("#save-tpl-name").value.trim();
          if (!name) return toast("请填写模板名称", "warn");
          const btn = root.querySelector("#save-tpl-ok");
          btn.disabled = true;
          btn.innerHTML = `<span class="spinner"></span>保存中`;
          try {
            const data = await api("/api/templates", {
              method: "POST",
              body: JSON.stringify({
                ...settings,
                prompt: $("prompt").value,
                expected_fields: $("expected-fields").value.trim(),
                name,
              }),
            });
            closeFn();
            await loadTemplates();
            $("template-select").value = data.template.id;
            toast(`模板「${name}」已保存`, "ok");
          } catch (err) {
            toast(err.message, "err", 5000);
            btn.disabled = false;
            btn.textContent = "保存模板";
          }
        });
      },
    });
    setTimeout(() => $("save-tpl-name")?.focus(), 30);
    void close;
  });

  function templateCardHtml(t) {
    const host = (() => {
      try {
        return new URL(t.base_url || "").host;
      } catch {
        return t.base_url || "";
      }
    })();
    const fields = Array.isArray(t.expected_fields) ? t.expected_fields : [];
    return `
      <div class="template-card" data-id="${t.id}">
        <div class="template-top">
          <div class="template-icon">${SVG("file")}</div>
          <div style="min-width:0;flex:1">
            <div class="template-name">${escapeHtml(t.name || "未命名模板")}</div>
            <div class="template-model" title="${escapeHtml(t.model || "")}">${escapeHtml(t.model || "未指定模型")} · ${escapeHtml(host)}</div>
          </div>
        </div>
        <div class="template-desc">${escapeHtml(truncate(t.prompt || "未填写提示词", 150))}</div>
        <div class="template-meta">
          <span class="chip">${SVG("cpu")}并发 ${t.concurrency ?? 6}</span>
          <span class="chip ${t.response_format_json !== false ? "blue" : ""}">${t.response_format_json !== false ? "JSON" : "文本"}</span>
          ${fields.length ? `<span class="chip">${fields.length} 个字段</span>` : ""}
        </div>
        <div class="template-actions">
          <button class="btn btn-primary btn-sm" data-action="apply">应用</button>
          <button class="btn btn-secondary btn-sm" data-action="edit">编辑</button>
          <button class="btn btn-danger btn-sm" data-action="delete">删除</button>
        </div>
      </div>`;
  }

  function renderTemplateCards() {
    if (!state.templates.length) {
      $("template-grid").innerHTML = `
        <div class="template-empty">
          <div class="empty-state">
            <div class="empty-icon">${SVG("file")}</div>
            <div class="empty-title">还没有保存的模板</div>
            <div class="empty-sub">在设置中配置好接口、提示词与运行参数后，点击“保存当前配置为模板”。</div>
          </div>
        </div>`;
      return;
    }
    $("template-grid").innerHTML = state.templates.map(templateCardHtml).join("");
    $("template-grid").querySelectorAll(".template-card").forEach((card) => {
      const id = card.dataset.id;
      const template = state.templates.find((t) => t.id === id);
      card.querySelectorAll("[data-action]").forEach((btn) => {
        btn.addEventListener("click", async (event) => {
          event.stopPropagation();
          const action = btn.dataset.action;
          if (action === "apply") {
            await applyTemplate(template);
          } else if (action === "edit") {
            openTemplateEditor(template);
          } else if (action === "delete") {
            const ok = await confirmDialog("删除模板", `确认删除模板「${template.name}」？此操作不可撤销。`, "删除");
            if (!ok) return;
            try {
              await api(`/api/templates/${id}`, { method: "DELETE" });
              toast("模板已删除", "ok");
              loadTemplates();
            } catch (err) {
              toast(err.message, "err");
            }
          }
        });
      });
    });
  }

  $("new-template-btn").addEventListener("click", () => openTemplateEditor(null));

  function openTemplateEditor(template) {
    const isNew = !template;
    const t = template || {
      name: "",
      base_url: "https://api.openai.com/v1",
      api_key: "",
      model: "",
      prompt: "",
      expected_fields: [],
      temperature: 0.2,
      max_tokens: null,
      response_format_json: true,
      concurrency: 6,
      retries: 2,
      timeout: 120,
      interval: 0,
    };
    const body = `
      <div class="form-grid">
        <div class="field span-12">
          <label>模板名称</label>
          <input class="input" id="tpl-name" value="${escapeHtml(t.name || "")}" placeholder="例如：工单质检 · GPT-4o" maxlength="80">
        </div>
        <div class="field span-8">
          <label>接口地址</label>
          <input class="input" id="tpl-base-url" value="${escapeHtml(t.base_url || "https://api.openai.com/v1")}" spellcheck="false">
        </div>
        <div class="field span-4">
          <label>模型名称</label>
          <input class="input" id="tpl-model" value="${escapeHtml(t.model || "")}" spellcheck="false" placeholder="gpt-4o-mini">
        </div>
        <div class="field span-12">
          <label>API Key</label>
          <input class="input" id="tpl-api-key" type="password" value="${escapeHtml(t.api_key || "")}" spellcheck="false" autocomplete="off">
        </div>
        <div class="field span-12">
          <label>提示词</label>
          <textarea class="input" id="tpl-prompt" style="min-height:150px">${escapeHtml(t.prompt || "")}</textarea>
        </div>
        <div class="field span-12">
          <label>期望输出字段 <span class="hint">逗号分隔，可选</span></label>
          <input class="input" id="tpl-expected" value="${escapeHtml(Array.isArray(t.expected_fields) ? t.expected_fields.join(", ") : t.expected_fields || "")}">
        </div>
        <div class="field span-4"><label>并发数</label><input class="input" id="tpl-concurrency" type="number" min="1" max="256" value="${t.concurrency ?? 6}"></div>
        <div class="field span-4"><label>重试次数</label><input class="input" id="tpl-retries" type="number" min="0" max="10" value="${t.retries ?? 2}"></div>
        <div class="field span-4"><label>超时（秒）</label><input class="input" id="tpl-timeout" type="number" min="5" max="900" value="${t.timeout ?? 120}"></div>
        <div class="field span-4"><label>请求间隔（秒）</label><input class="input" id="tpl-interval" type="number" min="0" max="120" step="0.1" value="${t.interval ?? 0}"></div>
        <div class="field span-4"><label>温度</label><input class="input" id="tpl-temperature" type="number" min="0" max="2" step="0.1" value="${t.temperature ?? 0.2}"></div>
        <div class="field span-4"><label>最大输出 tokens</label><input class="input" id="tpl-max-tokens" type="number" min="0" max="200000" value="${t.max_tokens ?? ""}" placeholder="默认"></div>
        <div class="field span-12">
          <div class="switch-row" style="padding-top:4px">
            <div class="switch-copy">
              <div class="switch-title">JSON 输出模式</div>
              <div class="switch-desc">要求模型返回 JSON 对象；接口不支持时自动降级。</div>
            </div>
            <div class="switch ${t.response_format_json !== false ? "on" : ""}" id="tpl-json-switch" role="switch" tabindex="0"></div>
          </div>
        </div>
      </div>`;
    const footer = `<button class="btn btn-secondary" data-cancel>取消</button><button class="btn btn-primary" id="tpl-save">${isNew ? "创建模板" : "保存修改"}</button>`;
    openModal({
      title: isNew ? "新建模板" : "编辑模板",
      subtitle: "保存后可一键应用到新的跑批任务。",
      body,
      footer,
      wide: true,
      onMount(root, closeFn) {
        bindSwitch(root.querySelector("#tpl-json-switch"));
        root.querySelector("[data-cancel]").addEventListener("click", closeFn);
        root.querySelector("#tpl-save").addEventListener("click", async () => {
          const value = (id) => root.querySelector(id).value.trim();
          const payload = {
            name: value("#tpl-name"),
            base_url: value("#tpl-base-url") || "https://api.openai.com/v1",
            api_key: value("#tpl-api-key"),
            model: value("#tpl-model"),
            prompt: root.querySelector("#tpl-prompt").value,
            expected_fields: value("#tpl-expected"),
            concurrency: Number(value("#tpl-concurrency") || 6),
            retries: Number(value("#tpl-retries") || 0),
            timeout: Number(value("#tpl-timeout") || 120),
            interval: Number(value("#tpl-interval") || 0),
            temperature: value("#tpl-temperature") === "" ? null : Number(value("#tpl-temperature")),
            max_tokens: value("#tpl-max-tokens") === "" ? null : Number(value("#tpl-max-tokens")),
            response_format_json: root.querySelector("#tpl-json-switch").classList.contains("on"),
          };
          if (!payload.name) return toast("请填写模板名称", "warn");
          if (!payload.api_key) return toast("请填写 API Key", "warn");
          if (!payload.model) return toast("请填写模型名称", "warn");
          const btn = root.querySelector("#tpl-save");
          btn.disabled = true;
          btn.innerHTML = `<span class="spinner"></span>保存中`;
          try {
            if (isNew) {
              await api("/api/templates", { method: "POST", body: JSON.stringify(payload) });
            } else {
              await api(`/api/templates/${template.id}`, { method: "PUT", body: JSON.stringify(payload) });
            }
            closeFn();
            await loadTemplates();
            toast(isNew ? "模板已创建" : "模板已更新", "ok");
          } catch (err) {
            toast(err.message, "err", 5000);
            btn.disabled = false;
            btn.textContent = isNew ? "创建模板" : "保存修改";
          }
        });
      },
    });
  }

  // ── Start task ─────────────────────────────────────
  $("start-btn").addEventListener("click", startTask);
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && state.view === "run" && !$("start-btn").disabled) {
      event.preventDefault();
      startTask();
    }
  });

  async function startTask() {
    if (state.starting) return;
    if (!state.file) return toast("请先上传表格", "warn");
    const settings = collectSettings();
    const dual = isDualOn();
    const second = dual ? runSecondModelValue() : "";
    const effective = {
      ...settings,
      model: runModelValue() || settings.model,
      dual_model_enabled: dual,
      second_model: second,
    };
    const prompt = $("prompt").value.trim();
    if (!prompt) return toast("请填写提示词", "warn");
    if (!effective.api_key || !effective.model) {
      toast("请先在设置中填写接口与模型", "warn");
      switchView("settings");
      return;
    }
    if (dual && !second) {
      toast("请选择第二个模型，或关闭双模型质检", "warn");
      return;
    }
    const parse = currentParseOptions();
    const templateId = $("run-template-select").value || "";
    const btn = $("start-btn");
    state.starting = true;
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner"></span>正在提交`;
    try {
      const data = await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          file_token: state.file.file_token,
          file_name: state.file.file_name,
          ...parse,
          ...effective,
          prompt,
          expected_fields: $("expected-fields").value.trim(),
          template_id: templateId,
          template_name: state.templates.find((t) => t.id === templateId)?.name || "",
        }),
      });
      resetFileUI();
      state.starting = false;
      btn.innerHTML = `<svg><use href="#i-play"/></svg>开始跑批`;
      btn.disabled = true;
      updateDock();
      toast("任务已开始", "ok");
      openTask(data.task.id);
    } catch (err) {
      toast(err.message, "err", 6000);
      state.starting = false;
      btn.innerHTML = `<svg><use href="#i-play"/></svg>开始跑批`;
      btn.disabled = false;
      updateDock();
    }
  }

  // ── Task list ──────────────────────────────────────
  function stopListPolling() {
    if (state.listPoll) {
      clearInterval(state.listPoll);
      state.listPoll = null;
    }
  }

  async function loadTasks(silent = false) {
    if (state.listLoading) return;
    state.listLoading = true;
    try {
      const data = await api("/api/tasks");
      state.tasks = data.tasks || [];
      $("nav-task-count").textContent = String(state.tasks.length);
      renderTaskList();
      const active = state.tasks.some(isActiveTask);
      stopListPolling();
      if (active && state.view === "tasks") {
        state.listPoll = setInterval(() => {
          if (state.view === "tasks") loadTasks(true);
        }, 3000);
      }
    } catch (err) {
      if (!silent) {
        $("task-list").innerHTML = `<div class="empty-state"><div class="empty-icon">${SVG("alert")}</div><div class="empty-title">任务加载失败</div><div class="empty-sub">${escapeHtml(err.message)}</div></div>`;
      }
    } finally {
      state.listLoading = false;
    }
  }

  $("task-filters").addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-filter]");
    if (!btn) return;
    state.taskFilter = btn.dataset.filter;
    $("task-filters").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
    renderTaskList();
  });
  $("task-search").addEventListener("input", () => {
    state.taskSearch = $("task-search").value.trim().toLowerCase();
    renderTaskList();
  });

  function taskRowHtml(task) {
    const status = statusInfo(task);
    const pct = Number(task.progress || 0);
    const active = isActiveTask(task);
    const fillClass = status.cls === "error" || status.cls === "interrupted" ? "red" : task.status === "completed" ? "green" : "";
    const resultText = `${fmtNumber(task.success || 0)} 成功${task.failed ? ` · ${fmtNumber(task.failed)} 失败` : ""}`;
    const modelLabel = task.dual_model_enabled && task.second_model ? `${task.model || "未指定模型"} + ${task.second_model}` : task.model || "未指定模型";
    return `
      <div class="task-row" data-id="${task.id}">
        <div class="file-icon">${SVG("sheet")}</div>
        <div class="task-info">
          <div class="task-name" title="${escapeHtml(task.file_name || "")}">${escapeHtml(task.file_name || "未命名文件")}</div>
          <div class="task-sub">
            <span>${escapeHtml(modelLabel)}</span>
            <span>${escapeHtml(fmtDate(task.created_at))}</span>
            <span>${fmtNumber(task.total || 0)} 行</span>
          </div>
        </div>
        <div class="task-progress">
          <div class="mini-track"><div class="mini-fill ${fillClass}" style="width:${Math.max(0, Math.min(100, pct))}%"></div></div>
          <div class="mini-label"><span>${active ? `${pct}%` : status.label}</span><span>${fmtNumber(task.completed || 0)} / ${fmtNumber(task.total || 0)}</span></div>
        </div>
        <div class="task-status">
          <span class="status-chip ${status.cls}"><span class="dot"></span>${status.label}</span>
          <span style="font-size:10.5px;color:var(--faint)">${escapeHtml(task.output_file ? "已生成 Excel" : "—")}</span>
        </div>
        <div class="task-result">
          <strong>${escapeHtml(status.cls === "error" ? "查看原因" : resultText)}</strong>
          <span>${escapeHtml(task.column_count || 0)} 列</span>
        </div>
      </div>`;
  }

  function renderTaskList() {
    let tasks = state.tasks.slice();
    if (state.taskFilter === "active") tasks = tasks.filter(isActiveTask);
    if (state.taskFilter === "completed") tasks = tasks.filter((t) => t.status === "completed");
    if (state.taskFilter === "failed") tasks = tasks.filter((t) => ["error", "interrupted", "stopped"].includes(t.status));
    if (state.taskSearch) {
      tasks = tasks.filter(
        (t) =>
          String(t.file_name || "").toLowerCase().includes(state.taskSearch) ||
          String(t.model || "").toLowerCase().includes(state.taskSearch)
      );
    }
    if (!tasks.length) {
      $("task-list").innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">${SVG("layers")}</div>
          <div class="empty-title">${state.tasks.length ? "没有符合条件的任务" : "还没有跑批任务"}</div>
          <div class="empty-sub">${state.tasks.length ? "试试调整筛选条件" : "上传表格并开始第一个批次分析。"}</div>
        </div>`;
      return;
    }
    $("task-list").innerHTML = tasks.map(taskRowHtml).join("");
    $("task-list").querySelectorAll(".task-row").forEach((row) => {
      row.addEventListener("click", () => openTask(row.dataset.id));
    });
  }

  // ── Task detail ────────────────────────────────────
  function stopDetailPolling() {
    if (state.detail.poll) {
      clearInterval(state.detail.poll);
      state.detail.poll = null;
    }
  }

  function openTask(taskId) {
    stopDetailPolling();
    releaseDetailResults();
    state.detail = {
      id: taskId,
      task: null,
      tab: "results",
      offset: 0,
      limit: 100,
      maxRows: 800,
      total: 0,
      rows: [],
      columns: [],
      fields: [],
      statusColumnB: "",
      secondModel: "",
      search: "",
      poll: null,
      errors: [],
      errorsLoaded: false,
      resultsLoaded: false,
      loadingResults: false,
    };
    $("result-search").value = "";
    switchView("task");
    setDetailTab("results");
    $("results-container").innerHTML = `<div class="loading-row"><span class="spinner"></span>正在读取任务…</div>`;
    refreshTask();
  }

  async function refreshTask() {
    const detail = state.detail;
    const id = detail.id;
    if (!id) return;
    try {
      const data = await api(`/api/tasks/${id}`);
      if (state.detail !== detail) return;
      detail.task = data.task;
      renderTaskDetail(data.task);
      const active = data.task.active || isActiveTask(data.task);
      if (active) {
        if (!detail.poll) {
          detail.poll = setInterval(async () => {
            if (state.view !== "task" || state.detail !== detail) return;
            try {
              const next = await api(`/api/tasks/${id}`);
              if (state.detail !== detail) return;
              detail.task = next.task;
              renderTaskDetail(next.task);
              if (!next.task.active && !isActiveTask(next.task)) {
                stopDetailPolling();
                loadResults(0);
                loadErrors();
              }
            } catch {
              /* 轮询失败不打断界面 */
            }
          }, 1200);
        }
      } else {
        stopDetailPolling();
      }
      if (!detail.resultsLoaded && (data.task.completed > 0 || !active)) {
        loadResults(0);
      }
      if (!detail.errorsLoaded && (data.task.failed > 0 || !active)) {
        loadErrors();
      }
    } catch (err) {
      if (state.detail !== detail) return;
      stopDetailPolling();
      $("task-title").textContent = "任务不存在或已删除";
      $("progress-sub").textContent = err.message;
      toast(err.message, "err");
    }
  }

  function renderTaskDetail(task) {
    const status = statusInfo(task);
    const chip = $("task-status-chip");
    chip.className = `status-chip ${status.cls}`;
    chip.innerHTML = `<span class="dot"></span>${status.label}`;
    $("task-title").textContent = task.file_name || "未命名任务";
    const dual = !!task.dual_model_enabled && !!task.second_model;
    const metaBits = [
      ["cpu", dual ? `${task.model || "未指定模型"} + ${task.second_model}` : task.model || "未指定模型"],
      ["clock", fmtDate(task.created_at)],
      ["sheet", `${fmtNumber(task.total || 0)} 行 × ${(task.columns || []).length} 列`],
      ["link", task.base_url || ""],
    ];
    $("task-meta-line").innerHTML = metaBits
      .filter(([, v]) => v)
      .map(([icon, value]) => `<span title="${escapeHtml(value)}">${SVG(icon)}${escapeHtml(truncate(value, 60))}</span>`)
      .join("");

    const pct = Math.max(0, Math.min(100, Number(task.progress) || 0));
    const circumference = 414.69;
    const ring = $("progress-ring");
    ring.style.strokeDashoffset = String(circumference * (1 - pct / 100));
    ring.style.stroke =
      task.status === "completed" ? "var(--green)" :
      ["error", "interrupted"].includes(task.status) ? "var(--red)" :
      task.status === "paused" ? "var(--orange)" : "var(--accent)";
    $("progress-value").innerHTML = `${pct}<small>%</small>`;
    $("progress-label").textContent = status.label;
    $("stat-total").textContent = fmtNumber(task.total || 0);
    $("stat-completed").textContent = fmtNumber(task.completed || 0);
    $("stat-success").textContent = fmtNumber(task.success || 0);
    $("stat-failed").textContent = fmtNumber(task.failed || 0);
    const speed = Number(task.items_per_second || 0);
    const avgSpeed = Number(task.avg_per_second || 0);
    $("stat-speed").innerHTML = `${speed.toFixed(1)}<small> 条/秒</small>`;
    $("stat-avg-speed").innerHTML = `${avgSpeed.toFixed(1)}<small> 条/秒</small>`;
    const dualSummary = $("dual-summary");
    if (dualSummary) {
      if (dual) {
        dualSummary.classList.remove("hidden");
        dualSummary.innerHTML = `<span class="chip purple">双模型</span><span>${escapeHtml(task.model || "模型1")} 成功 ${fmtNumber(task.success || 0)} / 失败 ${fmtNumber(task.failed || 0)}</span><span>${escapeHtml(task.second_model)} 成功 ${fmtNumber(task.success_b || 0)} / 失败 ${fmtNumber(task.failed_b || 0)}</span>`;
      } else {
        dualSummary.classList.add("hidden");
        dualSummary.innerHTML = "";
      }
    }
    $("task-stage-chip").textContent = stageLabel(task.stage);

    let title = "正在处理";
    if (task.status === "pending") title = "任务已排队";
    if (task.status === "completed") title = "批次分析已完成";
    if (task.status === "paused") title = "任务已暂停";
    if (task.status === "error") title = "任务执行失败";
    if (task.status === "stopped") title = "任务已停止";
    if (task.status === "interrupted") title = "任务已中断";
    if (task.status === "processing" && task.stage === "parsing") title = "正在解析表格";
    $("progress-title").textContent = title;

    let sub = "任务创建后会自动开始处理。";
    if (task.error) sub = task.error;
    else if (task.status === "paused") sub = "已暂停，点击“继续”恢复处理。";
    else if (task.status === "processing") {
      sub = speed > 0 ? `处理速度 ${speed.toFixed(1)} 条/秒 · 平均 ${avgSpeed.toFixed(1)} 条/秒` : "正在等待首批结果…";
    } else if (["completed", "stopped"].includes(task.status)) {
      sub = `完成 ${fmtNumber(task.completed || 0)} / ${fmtNumber(task.total || 0)} 行，成功 ${fmtNumber(task.success || 0)} 行，失败 ${fmtNumber(task.failed || 0)} 行。`;
      if (avgSpeed > 0) sub += ` 平均速度 ${avgSpeed.toFixed(1)} 条/秒。`;
      if (task.finished_at && task.started_at) {
        const duration = (new Date(task.finished_at).getTime() - new Date(task.started_at).getTime()) / 1000;
        if (duration > 0) sub += ` 用时 ${fmtDuration(duration)}。`;
      }
    }

    $("progress-sub").textContent = sub;
    $("download-btn").disabled = !task.output_file;
    $("download-jsonl-btn").disabled = !(task.completed > 0);
    $("progress-actions").innerHTML = renderProgressActions(task);
    bindProgressActions(task);
    $("error-tab-count").textContent = task.failed ? `(${fmtNumber(task.failed)})` : "";
    if (state.detail.tab === "info") renderInfo();
  }

  function renderProgressActions(task) {
    if (task.active || isActiveTask(task)) {
      const paused = task.status === "paused";
      return `
        <button class="btn btn-secondary" data-pa="${paused ? "resume" : "pause"}">${SVG(paused ? "play" : "pause")}${paused ? "继续" : "暂停"}</button>
        <button class="btn btn-danger" data-pa="stop">${SVG("stop")}停止并保存</button>
        <button class="btn btn-ghost" data-pa="results">刷新结果</button>`;
    }
    return `
      ${task.output_file ? `<button class="btn btn-primary" data-pa="download">${SVG("download")}下载 Excel</button>` : ""}
      <button class="btn btn-secondary" data-pa="results">${SVG("refresh")}刷新结果</button>
      <button class="btn btn-ghost" data-pa="new">新建跑批</button>`;
  }

  function bindProgressActions(task) {
    $("progress-actions").querySelectorAll("[data-pa]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.dataset.pa;
        if (action === "download") return downloadResult();
        if (action === "new") return switchView("run");
        if (action === "results") {
          await loadResults(0, false);
          return;
        }
        if (action === "pause" || action === "resume" || action === "stop") {
          if (action === "stop") {
            const ok = await confirmDialog(
              "停止任务",
              "停止后将不再处理剩余行，已完成部分会自动生成 Excel。确认停止？",
              "停止任务"
            );
            if (!ok) return;
          }
          btn.disabled = true;
          try {
            await api(`/api/tasks/${task.id}/${action}`, { method: "POST" });
            toast(action === "pause" ? "任务已暂停" : action === "resume" ? "任务已继续" : "正在停止并保存…", "ok");
            await refreshTask();
          } catch (err) {
            toast(err.message, "err");
          } finally {
            btn.disabled = false;
          }
        }
      });
    });
  }

  // ── Detail tabs ────────────────────────────────────
  function setDetailTab(tab) {
    state.detail.tab = tab;
    $("detail-tabs").querySelectorAll(".tab").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tab));
    $("tab-results").classList.toggle("hidden", tab !== "results");
    $("tab-errors").classList.toggle("hidden", tab !== "errors");
    $("tab-info").classList.toggle("hidden", tab !== "info");
    $("result-toolbar").classList.toggle("hidden", tab !== "results");
    if (tab === "errors" && !state.detail.errorsLoaded && state.detail.id) loadErrors();
    if (tab === "info") renderInfo();
    if (tab !== "results" && resultsObserver) {
      resultsObserver.disconnect();
      resultsObserver = null;
    }
    if (tab === "results") setupResultsObserver();
  }
  $("detail-tabs").addEventListener("click", (event) => {
    const btn = event.target.closest(".tab");
    if (btn) setDetailTab(btn.dataset.tab);
  });

  // ── Results：按需懒加载，限制常驻行数 ────────────────
  let resultsObserver = null;

  function releaseDetailResults() {
    if (resultsObserver) {
      resultsObserver.disconnect();
      resultsObserver = null;
    }
    const d = state.detail;
    d.rows = [];
    d.columns = [];
    d.fields = [];
    d.total = 0;
    d.offset = 0;
    d.resultsLoaded = false;
    d.loadingResults = false;
    d.search = "";
    const container = $("results-container");
    if (container) container.innerHTML = "";
  }

  function mergeUnique(list) {
    return [...new Set(list.filter(Boolean))];
  }

  async function loadResults(offset = 0, append = false) {
    const id = state.detail.id;
    const d = state.detail;
    if (!id || d.loadingResults) return;
    if (append && d.rows.length >= d.maxRows) {
      renderResults();
      return;
    }
    d.loadingResults = true;
    renderResults();
    let failed = false;
    try {
      const data = await api(`/api/tasks/${id}/results?offset=${offset}&limit=${d.limit}`);
      if (state.detail.id !== id) return;
      const pageRows = data.rows || [];
      if (append) {
        d.rows = d.rows.concat(pageRows);
        d.columns = mergeUnique([...d.columns, ...(data.columns || [])]);
        d.fields = mergeUnique([...d.fields, ...(data.fields || [])]);
      } else {
        d.rows = pageRows;
        d.columns = data.columns || [];
        d.fields = data.fields || [];
      }
      d.originalColumns = data.original_columns || d.originalColumns || [];
      d.statusColumn = data.status_column || d.statusColumn || "分析状态";
      d.statusColumnB = data.status_column_b || d.statusColumnB || "";
      d.secondModel = data.second_model || d.secondModel || "";
      d.total = Math.max(Number(data.total) || 0, d.rows.length);
      d.offset = (Number(data.offset) || 0) + pageRows.length;
      d.resultsLoaded = true;
    } catch (err) {
      failed = true;
      if (!append) {
        $("results-container").innerHTML = `<div class="empty-state"><div class="empty-icon">${SVG("alert")}</div><div class="empty-title">结果加载失败</div><div class="empty-sub">${escapeHtml(err.message)}</div></div>`;
      } else {
        toast(err.message, "err");
      }
    } finally {
      if (state.detail === d) {
        d.loadingResults = false;
        // 首次加载失败时保留错误提示，不让 renderResults 覆盖成“暂无结果”
        if (!failed || append) renderResults();
      }
    }
  }

  function loadMoreResults() {
    if (state.detail.loadingResults) return;
    if (state.detail.rows.length >= state.detail.total) return;
    if (state.detail.rows.length >= state.detail.maxRows) return;
    loadResults(state.detail.offset, true);
  }

  function setupResultsObserver() {
    if (resultsObserver) {
      resultsObserver.disconnect();
      resultsObserver = null;
    }
    const d = state.detail;
    if (d.tab !== "results" || d.loadingResults) return;
    if (d.rows.length >= d.total || d.rows.length >= d.maxRows) return;
    if (!("IntersectionObserver" in window)) return;
    const scroller = $("results-scroll");
    const sentinel = $("results-sentinel");
    if (!scroller || !sentinel) return;
    scroller.addEventListener(
      "scroll",
      () => {
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 120) {
          loadMoreResults();
        }
      },
      { passive: true }
    );
    resultsObserver = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) loadMoreResults();
      },
      { root: scroller, rootMargin: "160px 0px" }
    );
    resultsObserver.observe(sentinel);
  }

  function renderResults() {
    const d = state.detail;
    const task = d.task || {};
    const container = $("results-container");
    if (!d.rows.length) {
      if (resultsObserver) {
        resultsObserver.disconnect();
        resultsObserver = null;
      }
      const running = task.active || isActiveTask(task);
      container.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">${SVG(running ? "clock" : "table")}</div>
          <div class="empty-title">${running ? "正在跑批，结果会陆续写入" : "暂无结果"}</div>
          <div class="empty-sub">${running ? "任务结束后会自动展示完整结果，也可以点击“刷新”查看已产生的记录。" : "这个任务没有产生可解析的结果。"}</div>
        </div>`;
      $("results-pager").classList.add("hidden");
      return;
    }
    $("results-pager").classList.remove("hidden");
    const columns = d.columns;
    const query = d.search.toLowerCase();
    const rows = query
      ? d.rows.filter((row) => columns.some((c) => String(row[c] ?? "").toLowerCase().includes(query)))
      : d.rows;
    const head = `<tr><th class="index">#</th>${columns
      .map((c) => `<th title="${escapeHtml(c)}">${escapeHtml(c)}</th>`)
      .join("")}</tr>`;
    const statusColumn = d.statusColumn || "分析状态";
    const statusColumnB = d.statusColumnB || "";
    const body = rows
      .map((row, i) => {
        const globalIndex = Number(row._index) || i + 1;
        const cells = columns
          .map((c) => {
            const value = row[c] ?? "";
            if (c === statusColumn) {
              const ok = row._status === "completed";
              return `<td data-key="${escapeHtml(c)}"><span class="${ok ? "ok-text" : "fail-text"}">${escapeHtml(value)}</span></td>`;
            }
            if (statusColumnB && c === statusColumnB) {
              const ok = row._status_b === "completed";
              return `<td data-key="${escapeHtml(c)}"><span class="${ok ? "ok-text" : "fail-text"}">${escapeHtml(value)}</span></td>`;
            }
            return `<td title="${escapeHtml(value)}">${escapeHtml(truncate(value, 240))}</td>`;
          })
          .join("");
        return `<tr data-row="${i}"><td class="index">${globalIndex}</td>${cells}</tr>`;
      })
      .join("");
    container.innerHTML = `<div class="result-table"><div class="table-scroll" id="results-scroll"><table class="data"><thead>${head}</thead><tbody>${body}</tbody></table><div class="result-sentinel" id="results-sentinel"></div></div></div>`;
    container.querySelectorAll("tr[data-row]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const row = rows[Number(tr.dataset.row)];
        if (row) openRowDetail(row);
      });
    });

    const loaded = d.rows.length;
    const hasMore = loaded < d.total && loaded < d.maxRows;
    const filtered = query ? ` · 当前筛选 ${fmtNumber(rows.length)} 条` : "";
    $("results-range").textContent = `已加载 ${fmtNumber(loaded)} / ${fmtNumber(d.total)} 条${filtered}`;
    const note = $("results-window-note");
    if (d.total > d.maxRows && loaded >= d.maxRows) {
      note.textContent = `为保证流畅单次最多加载 ${fmtNumber(d.maxRows)} 条，完整结果请下载 Excel`;
    } else if (hasMore) {
      note.textContent = "滚动到底部自动继续加载";
    } else {
      note.textContent = "已全部加载";
    }
    const moreBtn = $("results-more");
    moreBtn.disabled = !hasMore || d.loadingResults;
    moreBtn.textContent = d.loadingResults
      ? "加载中…"
      : loaded >= d.maxRows && loaded < d.total
        ? `已达 ${fmtNumber(d.maxRows)} 条上限`
        : loaded >= d.total
          ? "已全部加载"
          : "加载更多";
    $("results-reset").disabled = loaded === 0;
    setupResultsObserver();
  }

  $("results-more").addEventListener("click", loadMoreResults);
  $("results-reset").addEventListener("click", () => {
    state.detail.search = "";
    $("result-search").value = "";
    loadResults(0, false);
  });
  $("refresh-results-btn").addEventListener("click", () => loadResults(0, false));
  $("result-search").addEventListener("input", () => {
    state.detail.search = $("result-search").value.trim();
    renderResults();
  });

  function openRowDetail(row) {
    const raw = row._raw || "";
    const error = row._error || "";
    const method = { json: "JSON", markdown: "Markdown 表格", lines: "键值对", raw: "原文" }[row._method] || row._method;
    const hasB = row._status_b !== undefined;
    const rawB = row._raw_b || "";
    const errorB = row._error_b || "";
    const methodB = { json: "JSON", markdown: "Markdown 表格", lines: "键值对", raw: "原文" }[row._method_b] || row._method_b;
    const originals = { ...row };
    ["_index", "_status", "_raw", "_error", "_method", "_status_b", "_raw_b", "_error_b", "_method_b"].forEach((k) => delete originals[k]);
    const firstModel = state.detail.task?.model || "模型1";
    const secondModel = state.detail.task?.second_model || "模型2";
    const body = `
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
        <span class="chip ${row._status === "completed" ? "green" : "red"}">${escapeHtml(firstModel)} ${row._status === "completed" ? "成功" : "失败"}</span>
        ${hasB ? `<span class="chip ${row._status_b === "completed" ? "green" : "red"}">${escapeHtml(secondModel)} ${row._status_b === "completed" ? "成功" : "失败"}</span>` : ""}
        <span class="chip">解析方式 ${escapeHtml(method || "—")}</span>
        <span class="chip">第 ${row._index} 行</span>
      </div>
      ${error ? `<div class="field"><label>错误信息</label><div class="prompt-box" style="color:var(--red)">${escapeHtml(error)}</div></div>` : ""}
      <div class="field" style="margin-top:12px"><label>模型原始返回</label><pre class="code-block">${escapeHtml(raw || "（空）")}</pre></div>
      ${hasB ? `
      ${errorB ? `<div class="field" style="margin-top:12px"><label>${escapeHtml(secondModel)} 错误信息</label><div class="prompt-box" style="color:var(--red)">${escapeHtml(errorB)}</div></div>` : ""}
      <div class="field" style="margin-top:12px"><label>${escapeHtml(secondModel)} 原始返回</label><pre class="code-block">${escapeHtml(rawB || "（空）")}</pre></div>
      <div class="field" style="margin-top:12px"><label>解析方式（${escapeHtml(secondModel)}）</label><div class="prompt-box">${escapeHtml(methodB || "—")}</div></div>` : ""}
      <div class="field" style="margin-top:12px"><label>原始记录</label><pre class="code-block">${escapeHtml(JSON.stringify(originals, null, 2))}</pre></div>`;
    openModal({ title: `第 ${row._index} 行 · 查看详情`, subtitle: "原始返回与解析后的字段", body, wide: true });
  }

  // ── Errors ─────────────────────────────────────────
  async function loadErrors() {
    const detail = state.detail;
    const id = detail.id;
    if (!id) return;
    try {
      const data = await api(`/api/tasks/${id}/errors?limit=500`);
      if (state.detail !== detail) return;
      detail.errors = data.errors || [];
      detail.errorsLoaded = true;
      renderErrors(data.total || 0);
    } catch (err) {
      if (state.detail !== detail) return;
      $("errors-container").innerHTML = `<div class="empty-state"><div class="empty-icon">${SVG("alert")}</div><div class="empty-title">失败明细加载失败</div><div class="empty-sub">${escapeHtml(err.message)}</div></div>`;
    }
  }

  function renderErrors(total) {
    const errors = state.detail.errors;
    $("error-tab-count").textContent = total ? `(${fmtNumber(total)})` : "";
    if (!errors.length) {
      $("errors-container").innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">${SVG("check")}</div>
          <div class="empty-title">没有失败记录</div>
          <div class="empty-sub">所有已处理的行都返回了结果。</div>
        </div>`;
      return;
    }
    $("errors-container").innerHTML = `
      <div style="margin-bottom:10px;font-size:11.5px;color:var(--muted)">共 ${fmtNumber(total)} 行失败${total > errors.length ? `，显示前 ${errors.length} 条` : ""}</div>
      <div class="error-list">${errors
        .map(
          (item, idx) => `
          <div class="error-item" data-error="${idx}">
            <div class="error-item-head">${SVG("alert")}第 ${item.row} 行</div>
            <div class="error-item-body">${escapeHtml(item.error || "未知错误")}</div>
            <div class="error-item-orig">${escapeHtml(JSON.stringify(item.original || {}).slice(0, 200))}</div>
          </div>`
        )
        .join("")}</div>`;
    $("errors-container").querySelectorAll("[data-error]").forEach((el) => {
      el.addEventListener("click", () => {
        const item = errors[Number(el.dataset.error)];
        openModal({
          title: `第 ${item.row} 行 · 失败详情`,
          body: `<div class="field"><label>错误信息</label><div class="prompt-box" style="color:var(--red)">${escapeHtml(item.error)}</div></div>
                 <div class="field" style="margin-top:12px"><label>原始记录</label><pre class="code-block">${escapeHtml(JSON.stringify(item.original || {}, null, 2))}</pre></div>`,
          wide: true,
        });
      });
    });
  }

  // ── Info ───────────────────────────────────────────
  function renderInfo() {
    const task = state.detail.task;
    if (!task) {
      $("info-container").innerHTML = "";
      return;
    }
    const dual = !!task.dual_model_enabled && !!task.second_model;
    const rows = [
      ["文件", task.file_name || "—"],
      ["工作表", task.sheet || "—"],
      ["格式", String(task.format || "").toUpperCase() || "—"],
      ["解析信息", `${task.encoding ? `编码 ${task.encoding}` : "编码自动"} · ${task.delimiter ? `分隔符「${delimiterName(task.delimiter)}」` : "分隔符自动"} · ${task.header_row ? `表头第 ${task.header_row} 行` : "无表头"}`],
      ["数据规模", `${fmtNumber(task.total)} 行 × ${(task.columns || []).length} 列`],
      ["模型", dual ? `${task.model || "—"}（模型1） + ${task.second_model}（模型2）` : task.model || "—"],
      ["双模型质检", dual ? `开启 · ${task.model} / ${task.second_model}` : "关闭"],
      ["接口地址", task.base_url || "—"],
      ["参数", `并发 ${task.concurrency ?? "—"} · 重试 ${task.retries ?? "—"} · 超时 ${task.timeout ?? "—"} 秒 · 间隔 ${task.interval ?? 0} 秒 · 温度 ${task.temperature ?? "默认"}`],
      ["JSON 输出", task.response_format_json ? "开启" : "关闭"],
      ["期望字段", (task.expected_fields || []).length ? (task.expected_fields || []).join("、") : "自动识别"],
      ["解析结果字段", (task.result_fields || []).length ? (task.result_fields || []).join("、") : "尚未生成"],
      ["模型2结果字段", dual ? ((task.result_fields_b || []).length ? (task.result_fields_b || []).join("、") : "尚未生成") : "—"],
      ["实时速度", `${Number(task.items_per_second || 0).toFixed(2)} 条/秒`],
      ["平均速度", `${Number(task.avg_per_second || 0).toFixed(2)} 条/秒`],
      ["使用模板", task.template_name || "—"],
      ["创建时间", fmtDate(task.created_at)],
      ["开始时间", fmtDate(task.started_at)],
      ["完成时间", fmtDate(task.finished_at)],
    ];
    $("info-container").innerHTML = `
      <div class="info-grid">
        ${rows.map(([k, v]) => `<div class="info-row"><div class="info-key">${escapeHtml(k)}</div><div class="info-val">${escapeHtml(v)}</div></div>`).join("")}
      </div>
      ${(task.warnings || []).length ? `<div class="warn-list" style="margin-top:14px">${task.warnings.map((w) => `<div class="warn-item">${SVG("alert")}<span>${escapeHtml(w)}</span></div>`).join("")}</div>` : ""}
      <div class="field" style="margin-top:16px"><label>提示词</label><div class="prompt-box">${escapeHtml(task.prompt || "—")}</div></div>
      <div class="field" style="margin-top:14px"><label>原始字段</label><div class="chip-cloud" style="max-height:none">${(task.columns || [])
        .map((c) => `<span class="col-chip" style="cursor:default">${escapeHtml(c)}</span>`)
        .join("")}</div></div>`;
  }

  // ── Task actions ───────────────────────────────────
  function downloadResult() {
    const task = state.detail.task;
    if (!task?.output_file) return toast("结果文件尚未生成", "warn");
    window.location.href = `/api/tasks/${task.id}/download`;
  }
  $("download-btn").addEventListener("click", downloadResult);
  $("download-jsonl-btn").addEventListener("click", () => {
    const task = state.detail.task;
    if (!task) return;
    window.location.href = `/api/tasks/${task.id}/download-jsonl`;
  });
  $("delete-task-btn").addEventListener("click", async () => {
    const task = state.detail.task;
    if (!task) return;
    const ok = await confirmDialog("删除任务", `确认删除任务「${task.file_name}」及其结果文件？此操作不可撤销。`, "删除");
    if (!ok) return;
    try {
      await api(`/api/tasks/${task.id}`, { method: "DELETE" });
      stopDetailPolling();
      toast("任务已删除", "ok");
      switchView("tasks");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ── AI 智能体 ─────────────────────────────────────
  function safeUrl(raw) {
    const url = String(raw || "").trim();
    if (!url) return "";
    if (/^(https?:\/\/|\/|#|mailto:)/i.test(url)) return url;
    return "";
  }

  function renderMarkdown(src) {
    if (!src) return "";
    const blocks = [];
    let text = String(src).replace(/\r\n?/g, "\n");
    text = text.replace(/```([\w+-]*)[ \t]*\n([\s\S]*?)```/g, (m, lang, code) => {
      blocks.push({ lang, code });
      return `\u0000B${blocks.length - 1}\u0000`;
    });
    const inline = (s) => {
      const codes = [];
      let out = escapeHtml(s).replace(/`([^`\n]+)`/g, (m, c) => {
        codes.push(c);
        return `\u0001${codes.length - 1}\u0001`;
      });
      out = out.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, url) => {
        const safe = safeUrl(url);
        return safe ? `<img class="md-img" src="${safe}" alt="${alt}">` : alt;
      });
      out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, label, url) => {
        const safe = safeUrl(url);
        return safe ? `<a href="${safe}" target="_blank" rel="noopener">${label}</a>` : label;
      });
      out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
      out = out.replace(/\u0001(\d+)\u0001/g, (m, idx) => `<code>${codes[Number(idx)] || ""}</code>`);
      return out;
    };
    const isTableSep = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line || "");
    const splitRow = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
    const lines = text.split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();
      const ph = trimmed.match(/^\u0000B(\d+)\u0000$/);
      if (ph) {
        const b = blocks[Number(ph[1])] || { lang: "code", code: "" };
        out.push(`<div class="md-code"><div class="md-code-head">${escapeHtml(b.lang || "code")}</div><pre><code>${escapeHtml(b.code)}</code></pre></div>`);
        i++;
        continue;
      }
      if (!trimmed) {
        i++;
        continue;
      }
      const heading = trimmed.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        const lvl = Math.min(4, heading[1].length);
        out.push(`<h${lvl}>${inline(heading[2])}</h${lvl}>`);
        i++;
        continue;
      }
      if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        out.push("<hr>");
        i++;
        continue;
      }
      if (trimmed.startsWith(">")) {
        const buf = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          buf.push(lines[i].trim().replace(/^>\s?/, ""));
          i++;
        }
        out.push(`<blockquote>${buf.map((l) => inline(l)).join("<br>")}</blockquote>`);
        continue;
      }
      if (trimmed.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const header = splitRow(trimmed);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        out.push(
          `<div class="md-table-wrap"><table class="md-table"><thead><tr>${header.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${rows
            .map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`)
            .join("")}</tbody></table></div>`
        );
        continue;
      }
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
          i++;
        }
        out.push(`<ul>${items.map((it) => `<li>${inline(it)}</li>`).join("")}</ul>`);
        continue;
      }
      if (/^\s*\d+[.)]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ""));
          i++;
        }
        out.push(`<ol>${items.map((it) => `<li>${inline(it)}</li>`).join("")}</ol>`);
        continue;
      }
      const buf = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,6}\s|>|\u0000B\d+\u0000)/.test(lines[i].trim()) &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+[.)]\s+/.test(lines[i]) &&
        !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim()) &&
        !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
      ) {
        buf.push(lines[i]);
        i++;
      }
      if (!buf.length) {
        out.push(`<p>${inline(line)}</p>`);
        i++;
      } else {
        out.push(`<p>${buf.map((l) => inline(l)).join("<br>")}</p>`);
      }
    }
    return out.join("");
  }

  const AGENT_PROMPTS = [
    "分析最近完成的跑批任务，生成一份 HTML 分析报告",
    "用对话数据发起一次双模型质检并汇总结果",
    "查看当前定时任务和可用技能",
    "/质检日报 /风险分析 汇总今日结果并生成报告（需先导入对应技能包）",
  ];

  function skillLabel(key) {
    if (!key) return "";
    return String(key).split(/[,，]/).map((k) => k.trim()).filter(Boolean).map((k) => {
      const found = (state.agent.skills || []).find((s) => s.id === k || s.name === k);
      return found ? found.name : k;
    }).join(" · ");
  }

  const SKILL_TRIGGER_RE = /(?:^|[\s（(【[「《])\/([^\s/，,。；;、）)】]」》]*)$/;

  function renderAgentSkillChips() {
    const box = $("agent-skill-chips");
    if (!box) return;
    const skills = state.agent.skills || [];
    if (!skills.length) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = `<span class="agent-skill-chips-label">可用技能（点击插入 / 引用，可多选）：</span>` +
      skills.map((s) => `<button class="agent-skill-chip" type="button" data-insert-skill="${escapeHtml(s.name)}" title="${escapeHtml(s.description || "")}">/${escapeHtml(s.name)}</button>`).join("");
  }

  function hideSkillMenu() {
    const menu = $("agent-skill-menu");
    if (menu) {
      menu.classList.add("hidden");
      menu.innerHTML = "";
    }
    state.agent.skillMenu = null;
  }

  function updateSkillMenu() {
    const input = $("agent-input");
    const menu = $("agent-skill-menu");
    if (!input || !menu) return;
    const cursor = input.selectionStart || 0;
    const before = input.value.slice(0, cursor);
    const match = before.match(SKILL_TRIGGER_RE);
    if (!match) {
      hideSkillMenu();
      return;
    }
    const query = match[1].toLowerCase();
    const start = cursor - match[1].length - 1;
    const items = (state.agent.skills || []).filter((s) =>
      !query || String(s.name).toLowerCase().includes(query) || String(s.id).toLowerCase().includes(query)
    );
    if (!items.length) {
      hideSkillMenu();
      return;
    }
    const prev = state.agent.skillMenu;
    const index = prev && prev.start === start ? Math.min(prev.index, items.length - 1) : 0;
    state.agent.skillMenu = { start, end: cursor, items, index };
    menu.innerHTML = items.map((s, i) => `<button class="agent-skill-menu-item${i === index ? " active" : ""}" type="button" data-pick-skill="${escapeHtml(s.name)}">
      <span class="agent-skill-menu-name">/${escapeHtml(s.name)}</span>
      <span class="agent-skill-menu-desc">${escapeHtml(s.description || s.id)}</span>
    </button>`).join("");
    menu.classList.remove("hidden");
  }

  function applySkillPick(name, replaceRange) {
    const input = $("agent-input");
    if (!input) return;
    const token = "/" + name + " ";
    const start = replaceRange ? replaceRange.start : (input.selectionStart || input.value.length);
    const end = replaceRange ? replaceRange.end : (input.selectionEnd || input.value.length);
    input.value = input.value.slice(0, start) + token + input.value.slice(end);
    const pos = start + token.length;
    input.focus();
    input.setSelectionRange(pos, pos);
    hideSkillMenu();
    autoGrowAgentInput();
  }

  function handleSkillMenuKey(event) {
    const menu = state.agent.skillMenu;
    const el = $("agent-skill-menu");
    if (!menu || !el || el.classList.contains("hidden")) return false;
    if (event.key === "ArrowDown") {
      menu.index = (menu.index + 1) % menu.items.length;
      updateSkillMenu();
      return true;
    }
    if (event.key === "ArrowUp") {
      menu.index = (menu.index - 1 + menu.items.length) % menu.items.length;
      updateSkillMenu();
      return true;
    }
    if (event.key === "Enter" || event.key === "Tab") {
      applySkillPick(menu.items[menu.index].name, { start: menu.start, end: menu.end });
      return true;
    }
    if (event.key === "Escape") {
      hideSkillMenu();
      return true;
    }
    return false;
  }

  async function loadAgentSkills(silent) {
    try {
      const data = await api("/api/agent/skills");
      state.agent.skills = data.skills || [];
      renderAgentSkillChips();
      return state.agent.skills;
    } catch (err) {
      if (!silent) toast(err.message, "err");
      return [];
    }
  }

  async function loadAgentConversations(silent) {
    try {
      const data = await api("/api/agent/conversations");
      state.agent.conversations = data.conversations || [];
      renderAgentConversations();
    } catch (err) {
      if (!silent) toast(err.message, "err");
    }
  }

  function renderAgentConversations() {
    const box = $("agent-conv-list");
    if (!box) return;
    const items = state.agent.conversations || [];
    const countEl = $("agent-history-count");
    if (countEl) countEl.textContent = String(items.length);
    if (!items.length) {
      box.innerHTML = `<div class="agent-conv-empty">还没有历史会话<br>发送第一条消息即可开始</div>`;
      return;
    }
    const currentId = state.agent.current?.id;
    box.innerHTML = items
      .map((item) => {
        const running = item.running ? `<span class="agent-conv-running" title="运行中"></span>` : "";
        return `<div class="agent-conv${item.id === currentId ? " active" : ""}" data-conv="${escapeHtml(item.id)}">
          <div class="agent-conv-main">
            <div class="agent-conv-title">${running}${escapeHtml(item.title || "新对话")}</div>
            <div class="agent-conv-sub">${escapeHtml(fmtDate(item.updated_at))}${item.message_count ? ` · ${item.message_count} 条` : ""}</div>
          </div>
          <button class="agent-conv-del" data-conv-del="${escapeHtml(item.id)}" title="删除会话">${SVG("trash")}</button>
        </div>`;
      })
      .join("");
  }

  function renderAgentEmpty() {
    const box = $("agent-messages");
    box.innerHTML = `<div class="agent-empty">
      <div class="agent-empty-icon">${SVG("spark")}</div>
      <div class="agent-empty-title">开始新的对话</div>
      <div class="agent-empty-desc">我可以调用工具查看跑批任务、读取结果、写代码生成报告与图表；点击「上传文件」、拖拽或粘贴表格即可在对话中发起跑批；输入 / 可引用一个或多个你导入的技能包，也可交给定时任务自动运行。</div>
      <div class="agent-prompts">
        ${AGENT_PROMPTS.map((p) => `<button class="agent-prompt" type="button" data-agent-prompt="${escapeHtml(p)}">${escapeHtml(p)}</button>`).join("")}
      </div>
    </div>`;
  }

  function agentArtifactHtml(item) {
    const name = String(item.name || "");
    const url = escapeHtml(item.url || "#");
    const isImg = /\.(png|jpe?g|gif|webp|svg)$/i.test(name);
    return `<a class="agent-artifact" href="${url}" target="_blank" rel="noopener" title="打开 ${escapeHtml(name)}">
      ${isImg ? `<img src="${url}" alt="${escapeHtml(name)}">` : SVG("file")}
      <span><b>${escapeHtml(name.split("/").pop() || name)}</b><small>${escapeHtml(fmtSize(item.size || 0))}</small></span>
    </a>`;
  }

  function agentStepHtml(step) {
    const ok = step.ok !== false;
    return `<details class="agent-step${ok ? "" : " err"}">
      <summary>
        <span class="agent-step-dot"></span>
        <span class="agent-step-name">${escapeHtml(step.name || "")}</span>
        <span class="agent-step-sum">${escapeHtml(step.summary || "")}</span>
        <span class="agent-step-ms">${Number(step.duration_ms || 0)}ms</span>
      </summary>
      <pre>${escapeHtml(step.arguments || "{}")}</pre>
    </details>`;
  }

  function agentMessageHtml(msg) {
    if (msg.role === "user") {
      const skillKeys = Array.isArray(msg.skills) && msg.skills.length
        ? msg.skills
        : (msg.skill ? String(msg.skill).split(/[,，]/).filter(Boolean) : []);
      const skill = skillKeys.length ? `<div class="agent-msg-meta">技能：${escapeHtml(skillLabel(skillKeys.join(",")))}</div>` : "";
      const atts = Array.isArray(msg.attachments) && msg.attachments.length
        ? `<div class="agent-msg-attachments">${msg.attachments.map((a) => `<a class="agent-msg-attach" href="${escapeHtml(a.url || "#")}" target="_blank" rel="noopener" title="打开 ${escapeHtml(a.name || "")}">${SVG("file")}<span>${escapeHtml(a.name || "附件")}</span></a>`).join("")}</div>`
        : "";
      return `<div class="agent-msg user"><div class="agent-msg-body"><div class="agent-bubble">${escapeHtml(msg.content || "").replace(/\n/g, "<br>")}${atts}</div>${skill}</div></div>`;
    }
    const steps = msg.steps || [];
    const running = msg.status === "running";
    const stepsHtml = steps.length
      ? `<details class="agent-steps"${running ? " open" : ""}>
          <summary>执行过程 · ${steps.filter((s) => s.ok !== false).length}/${steps.length} 步</summary>
          <div class="agent-step-list">${steps.map(agentStepHtml).join("")}</div>
        </details>`
      : "";
    const errorHtml = msg.error && msg.status === "error" ? `<div class="agent-error">${SVG("alert")}<span>${escapeHtml(msg.error)}</span></div>` : "";
    const body = msg.content ? `<div class="md">${renderMarkdown(msg.content)}</div>` : running ? `<div class="agent-thinking"><span class="spinner"></span>正在思考…</div>` : "";
    const artifacts = (msg.artifacts || []).length ? `<div class="agent-artifacts">${msg.artifacts.map(agentArtifactHtml).join("")}</div>` : "";
    const tail = running ? `<div class="agent-running"><span class="spinner"></span>${steps.length ? "正在执行工具…" : "正在思考…"}</div>` : "";
    return `<div class="agent-msg assistant">
      <div class="agent-avatar">${SVG("spark")}</div>
      <div class="agent-msg-body">
        ${stepsHtml}
        <div class="agent-bubble">${errorHtml}${body}${artifacts}</div>
        ${tail}
      </div>
    </div>`;
  }

  function applyAgentConversation(conv) {
    state.agent.current = conv;
    const box = $("agent-messages");
    $("agent-title").textContent = conv?.title || "新对话";
    $("agent-sub").textContent = conv?.running
      ? "智能体正在执行…"
      : "支持上传/拖拽/粘贴表格发起跑批；输入 / 调用技能，可一次引用多个技能";
    const stick = !box || box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    if (!conv || !(conv.messages || []).length) {
      renderAgentEmpty();
    } else {
      box.innerHTML = conv.messages.map(agentMessageHtml).join("");
      if (stick) box.scrollTop = box.scrollHeight;
    }
    const running = !!conv?.running;
    $("agent-stop-btn").classList.toggle("hidden", !running);
    $("agent-send-btn").disabled = running || state.agent.sending;
    $("agent-hint").textContent = running ? "正在执行，可随时停止" : "智能体会调用 MCP 工具取数、执行技能、编写代码生成报告";
    renderAgentConversations();
  }

  function stopAgentPolling() {
    if (state.agent.pollTimer) {
      clearInterval(state.agent.pollTimer);
      state.agent.pollTimer = null;
    }
  }

  function startAgentPolling() {
    stopAgentPolling();
    state.agent.pollTimer = setInterval(async () => {
      const cur = state.agent.current;
      if (!cur?.id) {
        stopAgentPolling();
        return;
      }
      try {
        const data = await api(`/api/agent/conversations/${cur.id}`);
        applyAgentConversation(data.conversation);
        if (!data.conversation.running) {
          stopAgentPolling();
          loadAgentConversations(true);
          loadAgentSkills(true);
        }
      } catch (err) {
        stopAgentPolling();
      }
    }, 800);
  }

  async function enterAgent() {
    if (!state.agent.loaded) {
      state.agent.loaded = true;
      await Promise.all([loadAgentSkills(true), loadAgentConversations(true)]);
    } else {
      loadAgentConversations(true);
      loadAgentSkills(true);
    }
    if (!state.agent.current) {
      $("agent-title").textContent = "新对话";
      $("agent-sub").textContent = "支持上传/拖拽/粘贴表格发起跑批；输入 / 调用技能，可一次引用多个技能";
      renderAgentEmpty();
      $("agent-stop-btn").classList.add("hidden");
      $("agent-send-btn").disabled = false;
    } else {
      applyAgentConversation(state.agent.current);
    }
  }

  async function selectAgentConversation(cid) {
    if (!cid) return;
    closeAgentHistory();
    clearAgentAttachments();
    if (state.agent.current?.id === cid && state.agent.current?.running) {
      startAgentPolling();
      return;
    }
    try {
      const data = await api(`/api/agent/conversations/${cid}`);
      state.agent.current = data.conversation;
      applyAgentConversation(data.conversation);
      if (data.conversation.running) startAgentPolling();
      else stopAgentPolling();
    } catch (err) {
      toast(err.message, "err");
      loadAgentConversations(true);
    }
  }

  function closeAgentHistory() {
    const pop = $("agent-history-pop");
    const btn = $("agent-history-btn");
    if (pop) pop.classList.add("hidden");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }

  function toggleAgentHistory() {
    const pop = $("agent-history-pop");
    const btn = $("agent-history-btn");
    if (!pop || !btn) return;
    const opening = pop.classList.contains("hidden");
    if (opening) {
      pop.classList.remove("hidden");
      btn.setAttribute("aria-expanded", "true");
      loadAgentConversations(true);
    } else {
      closeAgentHistory();
    }
  }

  function clearAgentAttachments() {
    state.agent.attachments = [];
    renderAgentAttachments();
  }

  function renderAgentAttachments() {
    const box = $("agent-attachments");
    if (!box) return;
    const atts = state.agent.attachments || [];
    box.classList.toggle("hidden", !atts.length);
    box.innerHTML = atts.map((a, i) => `<span class="agent-attach-chip" title="${escapeHtml(a.name || "")}">
      ${SVG("file")}<span class="agent-attach-name">${escapeHtml(a.name || "附件")}</span>
      <span class="agent-attach-size">${escapeHtml(fmtSize(a.size || 0))}</span>
      <button class="agent-attach-del" type="button" data-agent-attach-del="${i}" title="移除附件">${SVG("x")}</button>
    </span>`).join("");
  }

  function updateAgentUploadState() {
    const btn = $("agent-upload-btn");
    if (btn) btn.disabled = !!state.agent.uploading;
  }

  async function uploadAgentFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (state.agent.uploading) return toast("附件正在上传，请稍候", "warn");
    if ((state.agent.attachments || []).length + files.length > 20) {
      return toast("单条消息最多附带 20 个文件", "warn");
    }
    const cid = state.agent.current?.id || null;
    state.agent.uploading = true;
    updateAgentUploadState();
    let added = 0;
    for (const file of files) {
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await api("/api/agent/attachments", { method: "POST", body: fd, headers: {} });
        if (cid !== (state.agent.current?.id || null)) continue;
        state.agent.attachments.push(res.attachment);
        added++;
      } catch (err) {
        toast(`${file.name}：${err.message}`, "err");
      }
    }
    state.agent.uploading = false;
    updateAgentUploadState();
    renderAgentAttachments();
    if (added) toast(`已添加 ${added} 个附件，发送后智能体可直接读取并发起跑批`, "ok");
  }

  async function uploadAgentPastedText(text) {
    if (!text || !text.trim()) return;
    if (state.agent.uploading) return toast("附件正在上传，请稍候", "warn");
    const cid = state.agent.current?.id || null;
    state.agent.uploading = true;
    updateAgentUploadState();
    try {
      const res = await api("/api/agent/attachments/text", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      if (cid === (state.agent.current?.id || null)) {
        state.agent.attachments.push(res.attachment);
        renderAgentAttachments();
      }
      return res.attachment;
    } catch (err) {
      toast(`粘贴内容保存失败：${err.message}`, "err");
      return null;
    } finally {
      state.agent.uploading = false;
      updateAgentUploadState();
    }
  }

  function newAgentConversation() {
    stopAgentPolling();
    state.agent.current = null;
    hideSkillMenu();
    closeAgentHistory();
    clearAgentAttachments();
    applyAgentConversation(null);
    renderAgentConversations();
    $("agent-input").focus();
  }

  async function sendAgentMessage() {
    if (state.agent.sending) return;
    if (state.agent.uploading) return toast("附件仍在上传，请稍候", "warn");
    const input = $("agent-input");
    const text = input.value.trim();
    const tokens = (state.agent.attachments || []).map((a) => a.file_token).filter(Boolean);
    if (!text && !tokens.length) return;
    if (state.agent.current?.running) return toast("智能体正在执行，请稍候或先点击停止", "warn");
    state.agent.sending = true;
    $("agent-send-btn").disabled = true;
    const previous = input.value;
    const previousAttachments = (state.agent.attachments || []).slice();
    try {
      let cur = state.agent.current;
      if (!cur?.id) {
        const created = await api("/api/agent/conversations", { method: "POST", body: JSON.stringify({}) });
        cur = created.conversation;
        state.agent.current = cur;
      }
      hideSkillMenu();
      input.value = "";
      clearAgentAttachments();
      autoGrowAgentInput();
      const res = await api(`/api/agent/conversations/${cur.id}/messages`, {
        method: "POST",
        body: JSON.stringify({ content: text, attachments: tokens }),
      });
      applyAgentConversation(res.conversation);
      startAgentPolling();
      loadAgentConversations(true);
    } catch (err) {
      input.value = previous;
      state.agent.attachments = previousAttachments;
      renderAgentAttachments();
      autoGrowAgentInput();
      toast(err.message, "err");
    } finally {
      state.agent.sending = false;
      $("agent-send-btn").disabled = !!state.agent.current?.running;
    }
  }

  let agentLogTimer = null;

  async function refreshAgentLogView(cid) {
    const pre = $("agent-log-view");
    if (!pre) return;
    try {
      const data = await api(`/api/agent/conversations/${cid}/logs`);
      pre.textContent = data.exists ? data.content : "当前对话还没有执行日志。";
      const meta = $("agent-log-meta");
      if (meta) {
        const parts = [`会话：${data.title || "新对话"}`, "只显示当前对话的日志", "日志按自然月保留，每月自动清除旧月份"];
        if (data.running || state.agent.current?.running) parts.push("正在执行，自动刷新中");
        meta.textContent = parts.join(" · ");
      }
    } catch (err) {
      pre.textContent = `日志加载失败：${err.message}`;
    }
  }

  function openAgentLog() {
    const cur = state.agent.current;
    if (!cur?.id) return toast("当前还没有对话，暂无日志", "info");
    const cid = cur.id;
    openModal({
      title: "对话日志",
      subtitle: "记录这一对话每一步的模型与工具执行情况",
      wide: true,
      body: `<div class="agent-log-meta" id="agent-log-meta">正在加载…</div><pre class="agent-log-view" id="agent-log-view">加载中…</pre>`,
      footer: `<button class="btn btn-secondary" id="agent-log-refresh" type="button">刷新</button><button class="btn btn-secondary" id="agent-log-download" type="button">下载日志</button><button class="btn btn-secondary" id="agent-log-copy" type="button">复制全部</button><button class="btn btn-primary" data-close type="button">关闭</button>`,
      onMount(root) {
        refreshAgentLogView(cid);
        root.querySelector("#agent-log-refresh").addEventListener("click", () => refreshAgentLogView(cid));
        root.querySelector("#agent-log-copy").addEventListener("click", async () => {
          const pre = root.querySelector("#agent-log-view");
          try {
            await navigator.clipboard.writeText(pre?.textContent || "");
            toast("日志已复制", "ok");
          } catch {
            toast("复制失败，请手动选择日志文本复制", "err");
          }
        });
        root.querySelector("#agent-log-download").addEventListener("click", () => {
          const pre = root.querySelector("#agent-log-view");
          const blob = new Blob([pre?.textContent || ""], { type: "text/plain;charset=utf-8" });
          const url = URL.createObjectURL(blob);
          const link = document.createElement("a");
          const title = (state.agent.current?.title || "对话日志").replace(/[\\/:*?"<>|]/g, "_").slice(0, 40);
          link.href = url;
          link.download = `${title}_${cid.slice(0, 8)}_日志.txt`;
          document.body.appendChild(link);
          link.click();
          link.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
        if (agentLogTimer) clearInterval(agentLogTimer);
        agentLogTimer = setInterval(() => {
          if (!$("agent-log-view")) {
            clearInterval(agentLogTimer);
            agentLogTimer = null;
            return;
          }
          if (state.agent.current?.id === cid) refreshAgentLogView(cid);
        }, 2000);
      },
      onClose() {
        if (agentLogTimer) {
          clearInterval(agentLogTimer);
          agentLogTimer = null;
        }
      },
    });
  }

  function autoGrowAgentInput() {
    const el = $("agent-input");
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(200, Math.max(54, el.scrollHeight)) + "px";
  }

  $("agent-new-btn").addEventListener("click", newAgentConversation);
  $("agent-history-btn").addEventListener("click", (event) => {
    event.stopPropagation();
    toggleAgentHistory();
  });
  $("agent-history-pop").addEventListener("click", (event) => event.stopPropagation());
  $("agent-history-new").addEventListener("click", () => newAgentConversation());
  document.addEventListener("click", () => closeAgentHistory());
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeAgentHistory();
  });
  $("agent-send-btn").addEventListener("click", sendAgentMessage);
  $("agent-log-btn").addEventListener("click", openAgentLog);
  $("agent-upload-btn").addEventListener("click", () => $("agent-file-input").click());
  $("agent-file-input").addEventListener("change", (event) => {
    uploadAgentFiles(event.target.files);
    event.target.value = "";
  });
  $("agent-attachments").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-agent-attach-del]");
    if (!btn) return;
    const idx = Number(btn.dataset.agentAttachDel);
    if (Number.isInteger(idx) && state.agent.attachments[idx]) {
      state.agent.attachments.splice(idx, 1);
      renderAgentAttachments();
    }
  });
  $("agent-input").addEventListener("paste", (event) => {
    const cd = event.clipboardData;
    if (!cd) return;
    const files = Array.from(cd.files || []);
    if (files.length) {
      event.preventDefault();
      uploadAgentFiles(files);
      return;
    }
    const text = cd.getData("text/plain") || "";
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    if (lines.length >= 2) {
      const sep = lines[0].includes("\t") ? "\t" : ",";
      if (lines[0].split(sep).length >= 2) {
        event.preventDefault();
        const input = $("agent-input");
        const start = input.selectionStart ?? input.value.length;
        const end = input.selectionEnd ?? input.value.length;
        input.value = input.value.slice(0, start) + text + input.value.slice(end);
        input.setSelectionRange(start + text.length, start + text.length);
        autoGrowAgentInput();
        uploadAgentPastedText(text).then((att) => {
          if (att) toast("已识别为表格内容并保存为附件，可直接发起跑批", "ok");
        });
      }
    }
  });
  (() => {
    const composer = $("agent-composer");
    let depth = 0;
    const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
    composer.addEventListener("dragenter", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth++;
      composer.classList.add("drop-active");
    });
    composer.addEventListener("dragover", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    });
    composer.addEventListener("dragleave", () => {
      depth = Math.max(0, depth - 1);
      if (!depth) composer.classList.remove("drop-active");
    });
    composer.addEventListener("drop", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth = 0;
      composer.classList.remove("drop-active");
      uploadAgentFiles(event.dataTransfer.files);
    });
  })();
  $("agent-stop-btn").addEventListener("click", async () => {
    const cur = state.agent.current;
    if (!cur?.id) return;
    try {
      await api(`/api/agent/conversations/${cur.id}/stop`, { method: "POST" });
      toast("已请求停止", "info");
    } catch (err) {
      toast(err.message, "err");
    }
  });
  $("agent-input").addEventListener("input", () => {
    autoGrowAgentInput();
    updateSkillMenu();
  });
  $("agent-input").addEventListener("click", updateSkillMenu);
  $("agent-input").addEventListener("blur", () => setTimeout(hideSkillMenu, 120));
  $("agent-input").addEventListener("keydown", (event) => {
    if (handleSkillMenuKey(event)) {
      event.preventDefault();
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendAgentMessage();
    }
  });
  $("agent-skill-chips").addEventListener("click", (event) => {
    const chip = event.target.closest("[data-insert-skill]");
    if (!chip) return;
    const input = $("agent-input");
    if (document.activeElement === input) {
      applySkillPick(chip.dataset.insertSkill);
    } else {
      const base = input.value.trimEnd();
      input.value = (base ? base + " " : "") + "/" + chip.dataset.insertSkill + " ";
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
      autoGrowAgentInput();
    }
  });
  $("agent-skill-menu").addEventListener("mousedown", (event) => {
    const item = event.target.closest("[data-pick-skill]");
    if (item) {
      event.preventDefault();
      const menu = state.agent.skillMenu;
      applySkillPick(item.dataset.pickSkill, menu ? { start: menu.start, end: menu.end } : null);
    }
  });
  $("agent-messages").addEventListener("click", (event) => {
    const promptBtn = event.target.closest("[data-agent-prompt]");
    if (promptBtn) {
      const input = $("agent-input");
      input.value = promptBtn.dataset.agentPrompt || "";
      autoGrowAgentInput();
      input.focus();
    }
  });
  $("agent-conv-list").addEventListener("click", async (event) => {
    const del = event.target.closest("[data-conv-del]");
    if (del) {
      event.stopPropagation();
      const cid = del.dataset.convDel;
      const ok = await confirmDialog("删除会话", "确认删除该会话及其生成的文件？此操作不可撤销。", "删除");
      if (!ok) return;
      try {
        await api(`/api/agent/conversations/${cid}`, { method: "DELETE" });
        if (state.agent.current?.id === cid) newAgentConversation();
        await loadAgentConversations(true);
        toast("会话已删除", "ok");
      } catch (err) {
        toast(err.message, "err");
      }
      return;
    }
    const item = event.target.closest("[data-conv]");
    if (item) selectAgentConversation(item.dataset.conv);
  });

  // ── 智能体：技能包管理 ──────────────────────────────
  async function openAgentSkills() {
    await loadAgentSkills();
    let editing = "";
    let currentFiles = [];
    const body = `<div class="agent-modal-wrap">
      <div class="agent-modal-list" id="agent-skill-list"></div>
      <div class="agent-form">
        <div class="agent-form-actions" style="margin-bottom:10px">
          <button class="btn btn-primary btn-sm" id="skill-import-btn" type="button">导入技能包（.zip / .tar.gz）</button>
          <input type="file" id="skill-import-file" accept=".zip,.tar.gz,.tgz,.tar" hidden>
          <button class="btn btn-secondary btn-sm" id="skill-reset-btn" type="button">新建技能</button>
        </div>
        <div class="agent-form-row">
          <div class="field"><label>技能名称</label><input class="input" id="skill-name" placeholder="例如：风险对话分析"></div>
          <div class="field"><label>一句话说明</label><input class="input" id="skill-desc" placeholder="描述这个技能做什么，便于智能体自动匹配"></div>
        </div>
        <div class="field"><label>SKILL.md 执行步骤（Markdown）</label><textarea class="input" id="skill-content" rows="8" placeholder="1. 调用工具获取任务与数据&#10;2. 按 references/ 中规范分析&#10;3. 调用 run_python 生成 report.html"></textarea></div>
        <div class="field" id="skill-files-field" hidden>
          <label>技能包内文件（点击自由查看）</label>
          <div class="skill-files" id="skill-files"></div>
        </div>
        <div class="field" id="skill-preview-field" hidden>
          <label id="skill-preview-title">文件内容</label>
          <pre class="skill-preview" id="skill-preview"></pre>
        </div>
        <div class="agent-form-actions">
          <button class="btn btn-primary btn-sm" id="skill-save-btn" type="button">保存 SKILL.md</button>
        </div>
      </div>
    </div>`;
    openModal({
      title: "技能包管理",
      subtitle: "程序不内置任何技能。导入你自己的 .zip / .tar.gz 技能包（需含 SKILL.md），解包后智能体可自由查看包内文档、脚本与资料，并按技能智能调用运行",
      body,
      wide: true,
      onMount(root) {
        const listEl = root.querySelector("#agent-skill-list");
        const nameEl = root.querySelector("#skill-name");
        const descEl = root.querySelector("#skill-desc");
        const contentEl = root.querySelector("#skill-content");
        const filesField = root.querySelector("#skill-files-field");
        const filesEl = root.querySelector("#skill-files");
        const previewField = root.querySelector("#skill-preview-field");
        const previewTitle = root.querySelector("#skill-preview-title");
        const previewEl = root.querySelector("#skill-preview");
        const importBtn = root.querySelector("#skill-import-btn");
        const importInput = root.querySelector("#skill-import-file");

        const renderFiles = () => {
          if (!editing || !currentFiles.length) {
            filesField.hidden = true;
            previewField.hidden = true;
            return;
          }
          filesField.hidden = false;
          filesEl.innerHTML = currentFiles
            .map((f) => `<button class="skill-file-chip${f.path.toLowerCase() === "skill.md" ? " active" : ""}" type="button" data-skill-file="${escapeHtml(f.path)}">${escapeHtml(f.path)} <span>${fmtSize(f.size)}</span></button>`)
            .join("");
        };
        const showFile = async (sid, rel) => {
          try {
            const data = await api(`/api/agent/skills/${encodeURIComponent(sid)}/file?path=${encodeURIComponent(rel)}`);
            previewTitle.textContent = `${rel}（${fmtSize(data.file.size)}）`;
            previewEl.textContent = data.file.content + (data.file.truncated ? "\n\n…（内容较长，已截断；智能体可通过 read_skill_file 分段读取）" : "");
            previewField.hidden = false;
          } catch (err) {
            toast(err.message, "err");
          }
        };
        const fill = (skill) => {
          editing = skill ? skill.id : "";
          nameEl.value = skill?.name || "";
          descEl.value = skill?.description || "";
          contentEl.value = skill?.content || "";
          currentFiles = skill?.files || [];
          previewField.hidden = true;
          renderFiles();
          renderList();
          if (editing && currentFiles.length) showFile(editing, "SKILL.md");
        };
        const renderList = () => {
          const items = state.agent.skills || [];
          listEl.innerHTML = items.length
            ? items
                .map(
                  (s) => `<div class="agent-card${s.id === editing ? " active" : ""}">
                    <div class="agent-card-main">
                      <div class="agent-card-title">${escapeHtml(s.name)} <span class="agent-card-id">${escapeHtml(s.id)}</span></div>
                      <div class="agent-card-desc">${escapeHtml(s.description || "无说明")}</div>
                      <div class="agent-card-meta">${s.file_count || 1} 个文件 · ${fmtSize(s.size || 0)}</div>
                    </div>
                    <div class="agent-card-actions">
                      <button class="btn btn-secondary btn-sm" data-skill-edit="${escapeHtml(s.id)}" type="button">查看 / 编辑</button>
                      <button class="btn btn-danger btn-sm" data-skill-del="${escapeHtml(s.id)}" type="button">删除</button>
                    </div>
                  </div>`
                )
                .join("")
            : `<div class="agent-card-empty">尚未安装任何技能。点击上方「导入技能包」上传你的 .zip / .tar.gz 技能包，或新建技能。</div>`;
        };
        const loadOne = async (sid) => {
          const detail = await api(`/api/agent/skills/${encodeURIComponent(sid)}`);
          fill(detail.skill);
        };
        renderList();
        const first = (state.agent.skills || [])[0];
        if (first) loadOne(first.id).catch(() => {});

        importBtn.addEventListener("click", () => importInput.click());
        importInput.addEventListener("change", async () => {
          const file = importInput.files?.[0];
          importInput.value = "";
          if (!file) return;
          const form = new FormData();
          form.append("file", file);
          try {
            toast("正在解包分析技能包…", "info");
            const data = await api("/api/agent/skills/import", { method: "POST", body: form, headers: {} });
            await loadAgentSkills(true);
            fill(data.skill);
            toast(`技能包「${data.skill.name}」已导入（${data.skill.file_count} 个文件）`, "ok");
          } catch (err) {
            toast(err.message, "err");
          }
        });
        root.querySelector("#skill-reset-btn").addEventListener("click", () => fill(null));
        root.querySelector("#skill-save-btn").addEventListener("click", async () => {
          const payload = { name: nameEl.value.trim(), description: descEl.value.trim(), content: contentEl.value };
          if (!payload.name) return toast("请填写技能名称", "warn");
          if (!payload.content.trim()) return toast("请填写 SKILL.md 执行步骤", "warn");
          try {
            let saved;
            if (editing) {
              saved = (await api(`/api/agent/skills/${encodeURIComponent(editing)}`, { method: "PUT", body: JSON.stringify(payload) })).skill;
            } else {
              saved = (await api("/api/agent/skills", { method: "POST", body: JSON.stringify(payload) })).skill;
            }
            await loadAgentSkills(true);
            if (editing) {
              currentFiles = (await api(`/api/agent/skills/${encodeURIComponent(saved.id)}`)).skill.files || [];
            }
            fill(saved);
            toast("SKILL.md 已保存（技能包内其他文件保持不变）", "ok");
          } catch (err) {
            toast(err.message, "err");
          }
        });
        filesEl.addEventListener("click", (event) => {
          const chip = event.target.closest("[data-skill-file]");
          if (chip && editing) showFile(editing, chip.dataset.skillFile);
        });
        listEl.addEventListener("click", async (event) => {
          const editBtn = event.target.closest("[data-skill-edit]");
          if (editBtn) {
            loadOne(editBtn.dataset.skillEdit).catch((err) => toast(err.message, "err"));
            return;
          }
          const delBtn = event.target.closest("[data-skill-del]");
          if (delBtn) {
            const skill = (state.agent.skills || []).find((s) => s.id === delBtn.dataset.skillDel);
            const ok = await confirmDialog("删除技能", `确认删除技能包「${skill?.name || ""}」及其全部文件？`, "删除");
            if (!ok) return;
            try {
              await api(`/api/agent/skills/${encodeURIComponent(delBtn.dataset.skillDel)}`, { method: "DELETE" });
              await loadAgentSkills(true);
              if (editing === delBtn.dataset.skillDel) fill(null);
              else renderList();
              toast("技能已删除", "ok");
            } catch (err) {
              toast(err.message, "err");
            }
          }
        });
      },
    });
  }

  // ── 智能体：定时任务 ────────────────────────────────
  function scheduleWhenText(item) {
    if (item.mode === "interval") return `每 ${item.interval_minutes || 60} 分钟`;
    const days = item.weekdays || [];
    const dayText = days.length ? days.map((d) => "周" + "一二三四五六日"[d - 1]).join("、") : "每天";
    return `${dayText} ${item.daily_time || "09:00"}`;
  }

  function scheduleStatusChip(item) {
    const map = {
      running: ["orange", "执行中"],
      success: ["green", "成功"],
      error: ["red", "失败"],
      stopped: ["", "已停止"],
    };
    const [cls, label] = map[item.last_status] || ["", "未执行"];
    return `<span class="chip ${cls}">${label}</span>`;
  }

  async function openAgentSchedules(closeAndOpenConversation) {
    await loadAgentSkills();
    let schedules = [];
    let editingId = "";
    const body = `<div class="agent-modal-wrap">
      <div class="agent-modal-list" id="sched-list"></div>
      <div class="agent-form">
        <div class="agent-form-row">
          <div class="field"><label>任务名称</label><input class="input" id="sched-name" placeholder="例如：每日质检日报"></div>
          <div class="field"><label>使用技能（可选）</label><select class="select" id="sched-skill"></select></div>
        </div>
        <div class="field"><label>到点后发给智能体的指令</label><textarea class="input" id="sched-prompt" rows="3" placeholder="例如：汇总今天的跑批任务，生成日报报告"></textarea></div>
        <div class="agent-form-row">
          <div class="field"><label>调度方式</label>
            <select class="select" id="sched-mode">
              <option value="daily">每天 / 每周固定时间</option>
              <option value="interval">每隔 N 分钟</option>
            </select>
          </div>
          <div class="field" id="sched-interval-wrap"><label>间隔分钟数</label><input class="input" id="sched-interval" type="number" min="1" max="10080" value="60"></div>
        </div>
        <div class="field" id="sched-daily-wrap"><label>执行时间（HH:MM）</label><input class="input" id="sched-time" type="time" value="09:00"></div>
        <div class="field" id="sched-weekdays-wrap"><label>每周执行日（不选表示每天）</label>
          <div class="agent-weekdays">
            ${["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
              .map((label, idx) => `<label class="agent-weekday"><input type="checkbox" value="${idx + 1}">${label}</label>`)
              .join("")}
          </div>
        </div>
        <label class="agent-inline-check"><input type="checkbox" id="sched-enabled" checked>启用该定时任务</label>
        <div class="agent-form-actions">
          <button class="btn btn-secondary btn-sm" id="sched-reset-btn" type="button">新建定时任务</button>
          <button class="btn btn-primary btn-sm" id="sched-save-btn" type="button">保存定时任务</button>
        </div>
      </div>
    </div>`;
    openModal({
      title: "定时任务",
      subtitle: "到点后智能体会新建一个会话自动执行指令（可结合技能生成报告），即使界面未打开也会运行",
      body,
      wide: true,
      onMount(root) {
        const listEl = root.querySelector("#sched-list");
        const nameEl = root.querySelector("#sched-name");
        const skillEl = root.querySelector("#sched-skill");
        const promptEl = root.querySelector("#sched-prompt");
        const modeEl = root.querySelector("#sched-mode");
        const intervalEl = root.querySelector("#sched-interval");
        const timeEl = root.querySelector("#sched-time");
        const weekdaysEl = root.querySelector("#sched-weekdays-wrap");
        const enabledEl = root.querySelector("#sched-enabled");
        skillEl.innerHTML = renderAgentSkillOptions("");
        const syncMode = () => {
          const isInterval = modeEl.value === "interval";
          root.querySelector("#sched-interval-wrap").classList.toggle("hidden", !isInterval);
          root.querySelector("#sched-daily-wrap").classList.toggle("hidden", isInterval);
          weekdaysEl.classList.toggle("hidden", isInterval);
        };
        const resetForm = () => {
          editingId = "";
          nameEl.value = "";
          skillEl.value = "";
          promptEl.value = "";
          modeEl.value = "daily";
          intervalEl.value = "60";
          timeEl.value = "09:00";
          enabledEl.checked = true;
          root.querySelectorAll(".agent-weekday input").forEach((cb) => (cb.checked = false));
          syncMode();
          renderList();
        };
        const fillForm = (item) => {
          editingId = item.id;
          nameEl.value = item.name || "";
          skillEl.value = item.skill || "";
          promptEl.value = item.prompt || "";
          modeEl.value = item.mode || "daily";
          intervalEl.value = item.interval_minutes || 60;
          timeEl.value = item.daily_time || "09:00";
          enabledEl.checked = item.enabled !== false;
          const days = item.weekdays || [];
          root.querySelectorAll(".agent-weekday input").forEach((cb) => {
            cb.checked = days.includes(Number(cb.value));
          });
          syncMode();
          renderList();
        };
        const renderList = () => {
          if (!schedules.length) {
            listEl.innerHTML = `<div class="agent-card-empty">还没有定时任务，填写下方表单即可创建</div>`;
            return;
          }
          listEl.innerHTML = schedules
            .map((item) => {
              const convBtn = item.last_conversation_id
                ? `<button class="btn btn-secondary btn-sm" data-sched-open="${escapeHtml(item.last_conversation_id)}" type="button">查看会话</button>`
                : "";
              const toggleLabel = item.enabled ? "停用" : "启用";
              return `<div class="agent-card${item.id === editingId ? " active" : ""}">
                <div class="agent-card-main">
                  <div class="agent-card-title">${escapeHtml(item.name)} ${scheduleStatusChip(item)}${item.enabled ? "" : ` <span class="chip">已停用</span>`}</div>
                  <div class="agent-card-desc">${escapeHtml(scheduleWhenText(item))} · 下次执行：${escapeHtml(fmtDate(item.next_run_at))}${item.skill ? ` · 技能：${escapeHtml(skillLabel(item.skill))}` : ""}${item.last_error ? `\n上次错误：${escapeHtml(item.last_error)}` : ""}</div>
                </div>
                <div class="agent-card-actions">
                  ${convBtn}
                  <button class="btn btn-secondary btn-sm" data-sched-run="${escapeHtml(item.id)}" type="button">立即执行</button>
                  <button class="btn btn-secondary btn-sm" data-sched-toggle="${escapeHtml(item.id)}" type="button">${toggleLabel}</button>
                  <button class="btn btn-secondary btn-sm" data-sched-edit="${escapeHtml(item.id)}" type="button">编辑</button>
                  <button class="btn btn-danger btn-sm" data-sched-del="${escapeHtml(item.id)}" type="button">删除</button>
                </div>
              </div>`;
            })
            .join("");
        };
        const reload = async () => {
          const data = await api("/api/agent/schedules");
          schedules = data.schedules || [];
          renderList();
        };
        modeEl.addEventListener("change", syncMode);
        root.querySelector("#sched-reset-btn").addEventListener("click", resetForm);
        root.querySelector("#sched-save-btn").addEventListener("click", async () => {
          const weekdays = Array.from(root.querySelectorAll(".agent-weekday input:checked")).map((cb) => Number(cb.value));
          const payload = {
            name: nameEl.value.trim() || "定时任务",
            prompt: promptEl.value.trim(),
            skill: skillEl.value || "",
            mode: modeEl.value,
            daily_time: timeEl.value || "09:00",
            weekdays,
            interval_minutes: Number(intervalEl.value) || 60,
            enabled: enabledEl.checked,
          };
          if (!payload.prompt) return toast("请填写发给智能体的指令", "warn");
          try {
            if (editingId) {
              await api(`/api/agent/schedules/${editingId}`, { method: "PUT", body: JSON.stringify(payload) });
            } else {
              await api("/api/agent/schedules", { method: "POST", body: JSON.stringify(payload) });
            }
            toast("定时任务已保存", "ok");
            resetForm();
            await reload();
          } catch (err) {
            toast(err.message, "err");
          }
        });
        listEl.addEventListener("click", async (event) => {
          const runBtn = event.target.closest("[data-sched-run]");
          if (runBtn) {
            try {
              await api(`/api/agent/schedules/${runBtn.dataset.schedRun}/run`, { method: "POST" });
              toast("已触发执行，稍后可在“查看会话”中查看结果", "ok");
              setTimeout(() => reload().catch(() => {}), 1200);
            } catch (err) {
              toast(err.message, "err");
            }
            return;
          }
          const toggleBtn = event.target.closest("[data-sched-toggle]");
          if (toggleBtn) {
            const item = schedules.find((s) => s.id === toggleBtn.dataset.schedToggle);
            if (!item) return;
            try {
              await api(`/api/agent/schedules/${item.id}`, { method: "PUT", body: JSON.stringify({ enabled: !item.enabled }) });
              await reload();
            } catch (err) {
              toast(err.message, "err");
            }
            return;
          }
          const editBtn = event.target.closest("[data-sched-edit]");
          if (editBtn) {
            const item = schedules.find((s) => s.id === editBtn.dataset.schedEdit);
            if (item) fillForm(item);
            return;
          }
          const delBtn = event.target.closest("[data-sched-del]");
          if (delBtn) {
            const ok = await confirmDialog("删除定时任务", "确认删除该定时任务？", "删除");
            if (!ok) return;
            try {
              await api(`/api/agent/schedules/${delBtn.dataset.schedDel}`, { method: "DELETE" });
              if (editingId === delBtn.dataset.schedDel) resetForm();
              await reload();
              toast("定时任务已删除", "ok");
            } catch (err) {
              toast(err.message, "err");
            }
            return;
          }
          const openBtn = event.target.closest("[data-sched-open]");
          if (openBtn && closeAndOpenConversation) closeAndOpenConversation(openBtn.dataset.schedOpen);
        });
        syncMode();
        reload().catch((err) => toast(err.message, "err"));
      },
    });
  }

  // ── 智能体：MCP 信息 ────────────────────────────────
  async function openAgentMcp() {
    let info = { tools: [], mcp_http: "/mcp", mcp_stdio: "python -m app.mcp_server" };
    try {
      info = await api("/api/agent/tools");
    } catch (err) {
      toast(err.message, "err");
    }
    const origin = location.origin || "";
    const body = `<div class="agent-mcp-wrap">
      <div class="agent-mcp-block">
        <div class="agent-mcp-title">MCP 服务已内置，能力覆盖全部人工操作</div>
        <div class="agent-mcp-desc">外部智能体 / MCP 客户端（如 Claude Desktop、Cursor、Cline 等支持 MCP 的工具）可以连接本程序，调用与界面完全一致的 ${info.tools.length} 个工具：查询与发起跑批、读取结果、管理模板与设置、读写表格、执行代码、管理技能与定时任务。</div>
      </div>
      <div class="agent-mcp-block">
        <div class="agent-mcp-title">HTTP 方式（程序运行时）</div>
        <div class="agent-code-block">${escapeHtml(origin)}/mcp</div>
        <div class="agent-mcp-desc">Streamable HTTP JSON-RPC 2.0 接口：POST 请求即可完成 initialize / tools/list / tools/call。</div>
      </div>
      <div class="agent-mcp-block">
        <div class="agent-mcp-title">stdio 方式（供命令行客户端配置）</div>
        <div class="agent-code-block">python -m app.mcp_server</div>
        <div class="agent-mcp-desc">打包后的程序也可使用：<code>QuickXiaoA.exe --mcp</code>（本地 Python 源码目录下推荐使用上面的命令）。</div>
      </div>
      <div class="agent-mcp-block">
        <div class="agent-mcp-title">可用工具（${info.tools.length}）</div>
        <div class="agent-mcp-tools">
          ${info.tools.map((t) => `<div class="agent-mcp-tool"><code>${escapeHtml(t.name)}</code><span>${escapeHtml(t.description)}</span></div>`).join("")}
        </div>
      </div>
    </div>`;
    openModal({ title: "MCP 服务", subtitle: "智能体通过同一套工具操作本程序，外部 MCP 客户端也可以接入", body, wide: true });
  }

  $("agent-skills-btn").addEventListener("click", openAgentSkills);
  $("agent-skills-shortcut").addEventListener("click", openAgentSkills);
  $("agent-schedules-btn").addEventListener("click", () =>
    openAgentSchedules(async (cid) => {
      document.querySelectorAll(".modal-backdrop [data-close]").forEach((btn) => btn.click());
      switchView("agent");
      await selectAgentConversation(cid);
    })
  );
  $("agent-mcp-btn").addEventListener("click", openAgentMcp);

  // ── Boot ───────────────────────────────────────────
  async function boot() {
    updatePromptCount();
    renderToc("run");
    await loadSettings();
    await loadTemplates();
    renderRunTemplateSelect();
    renderRunModelSelect();
    updateDock();
    loadSystem();
    loadNetworkInterfaces(true);
    document.querySelectorAll("textarea.input").forEach((el) => {
      el.addEventListener("input", () => {
        if (el.id === "prompt") updatePromptCount();
      });
    });
    const query = new URLSearchParams(location.search);
    const initialTask = query.get("task");
    if (initialTask) {
      openTask(initialTask);
    } else {
      const initialView = query.get("view");
      if (["agent", "tasks", "templates", "settings"].includes(initialView)) {
        switchView(initialView);
        const initialConv = query.get("conv");
        if (initialView === "agent" && initialConv) selectAgentConversation(initialConv);
      }
    }
  }

  boot();
})();
