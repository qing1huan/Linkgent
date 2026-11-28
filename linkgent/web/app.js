"use strict";
const $ = (id) => document.getElementById(id);
const key = "linkgent.session";
const initial = new URLSearchParams(location.hash.slice(1)).get("session");
if (initial) {
  sessionStorage.setItem(key, initial);
  history.replaceState(null, "", location.pathname);
}
const token = sessionStorage.getItem(key) || "";
let snapshot = null,
  view = "home",
  selected = null,
  mode = "chat",
  project = null;
let chat = null,
  task = null,
  locked = false,
  timer = null,
  turnRender = "",
  recentRender = "",
  taskRender = "";
let viewGeneration = 0,
  repoGeneration = 0;
const drafts = new Map();
const modelChoices = new Map();
let pickerRender = "",
  restoreChat = sessionStorage.getItem("linkgent.chat");
let retryMessage = null;
let returnToChat = null;
const errors = {
  SESSION_REQUIRED: "请通过本机的 Linkgent 启动器重新打开工作台。",
  MISSING_CODEX: "请到账号连接重新检测本机的 Codex 运行程序。",
  INSTALL_CANCELLED: "下载已停止。可以重新检测桌面应用中的 Codex。",
  AUTH_REQUIRED: "请先连接 ChatGPT。仓库自动执行还需要确认个人订阅。",
  NO_ANTIGRAVITY: "尚未找到 Antigravity。请安装官方客户端，或在账号连接中指定位置。",
  INVALID_CLIENT: "请选择已安装的 Antigravity 应用或可执行文件。",
  OPEN_CLIENT: "请先打开官方客户端。",
  LOGIN_URL: "Codex 返回的授权页面无法验证。请更新官方客户端后重试。",
  LOGIN_CANCELLED: "已取消登录。",
  LOGIN_FAILED: "登录未完成。请重试官方授权。",
  LOGIN_TIMEOUT: "授权已超时，请重新登录。",
  INSTALL_FAILED: "安装未完成。请检查网络后重试，或使用官方安装说明。",
  BAD_DOWNLOAD: "安装包校验失败，请重新下载。",
  UNSUPPORTED_PLATFORM: "此平台请通过官方说明安装 Codex。",
  ACCOUNT_BUSY: "正在处理账号操作，请稍候。",
  INVALID_REPO: "请选择至少有一个提交的本地 Git 仓库。",
  INVALID_GATE: "请选择基线中的验收，或填写可运行的验收命令。",
  BASE_MOVED: "仓库基线已变化，请重新读取。",
  ACTIVE_TASK: "这个仓库已有活动任务，可从最近会话打开。",
  INVALID_SCOPE: "请检查允许修改的路径。",
  UNSAFE_LAYOUT: "请选择和 Linkgent 私有数据目录分开的仓库。",
  GIT_ERROR: "Git 操作未完成，请检查仓库和 Git 安装。",
  OUTSIDE_OWNED_PATHS: "改动超出任务允许的路径。",
  SENSITIVE_TRACKED: "仓库的已提交内容含敏感路径，无法创建安全副本。",
  TOO_LARGE: "仓库超过当前捕获上限。",
  WRONG_STATE: "任务状态已更新，请查看最新进度。",
  SOURCE_CHANGED: "副本发生变化，请停止编辑后重新预览。",
  STALE_REVIEW: "候选已变化，请重新审查。",
  STALE_DECISION: "事项版本已变化，请重新打开。",
  ISOLATION_UNAVAILABLE: "本机执行沙箱预检未通过。可转为官方客户端人工交接。",
  PROBE_FAILED: "请重新检测本机 Codex 的连接状态。",
  NATIVE_STATE_READ_ONLY: "Codex 无法写入自己的本机状态目录。",
  MCP_UNAVAILABLE: "受管 Codex 会话未发现任务工具。",
  PROVIDER_TIMEOUT: "官方服务响应超时，可以重试。",
  PROVIDER_ERROR: "Codex 未能完成请求，请检查官方客户端。",
  PROTOCOL_ERROR: "当前 Codex 协议无法完成操作，请使用兼容的官方版本。",
  APP_SERVER_EXIT: "官方 App Server 已退出。",
  CHAT_BUSY: "请等待当前回复结束。",
  MODEL_UNAVAILABLE: "这个模型已不在当前账号的列表中，请重新选择。",
  TURN_ENDED: "刚才的回复已结束，草稿还在，可以作为下一条消息发送。",
  STEER_REJECTED: "Codex 未确认这条补充。草稿已保留。",
  CHAT_CANCELLED: "已停止生成。",
  CHAT_INTERRUPTED: "上次生成已中断，可继续对话。",
  EMPTY_REPLY: "Codex 未返回文本回复。",
  RATE_LIMIT: "当前订阅达到使用限额。",
  PERMISSION_DENIED: "运行所需权限未获批准。",
  REF_CHECKED_OUT: "集成分支在其他工作树中使用，请释放后重试。",
  CLIENT_OPEN_FAILED: "客户端打开失败，可在官方客户端手动打开所示目录。",
  INVALID_REQUEST: "请求参数无效。",
  LOCAL_ERROR: "本机操作未完成，请刷新状态后再试。",
  OFFLINE: "无法连接本机服务，请重新打开启动器。",
};
const states = {
  DRAFT: "草稿",
  READY: "待执行",
  RUNNING: "执行中",
  WAITING_USER: "等待操作",
  COOLDOWN_WAIT: "额度冷却中",
  VERIFYING: "验收中",
  REVIEWING: "审查中",
  MERGING: "集成中",
  DONE: "已完成",
  CANCELLED: "已取消",
  FAILED: "失败",
};
const reasons = {
  INTERACTIVE_HANDOFF: "工作副本已准备好，等待你在官方客户端完成修改。",
  REVIEW_REQUIRED: "独立验收已通过，请查看候选差异并作出审查决定。",
  REPAIR_REQUIRED: "验收发现未满足的断言，可交给 Agent 继续修复。",
  CHANGES_REQUESTED: "已要求修改，可继续运行。",
  REPAIR_BUDGET: "已用完本轮修复次数，请处理待决事项。",
  TURN_ENDED_WITHOUT_SUBMIT: "Codex 回合结束，进度已保存。",
  RECOVERED_CHECKPOINT: "已恢复最近的稳定检查点。",
  CONTRACT_CHANGE: "请审查契约变更提案。",
  DECISION_REQUIRED: "有一项工程决定等待确认。",
  MERGE_DIVERGED: "集成分支发生变化，请核对引用后继续。",
};
const eventNames = {
  created: "已创建任务",
  checkpoint: "已保存检查点",
  candidate_created: "已冻结候选",
  gate_result: "验收结束",
  handoff_exported: "已导出人工副本",
  handoff_imported: "已确认返回快照",
  native_session: "已连接原生 Codex",
  context_read: "已读取任务契约",
  integrated: "已更新集成分支",
  codex_probe: "已检查订阅状态",
  provider_activity: "执行端活动",
  provider_usage: "已更新用量",
  provider_rate_window: "已更新额度窗口",
  provider_fault: "执行端中断",
  quarantined: "已隔离先前的工作副本",
  capture_deferred: "等待稳定检查点",
  fault: "运行遇到问题",
};
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function bind(id, handler) {
  $(id).addEventListener("click", handler);
}
function friendly(code, detail) {
  return errors[code] || reasons[code] || detail || code || "操作未完成。";
}
function notify(message) {
  const n = $("notice");
  n.textContent = message;
  n.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (n.hidden = true), 5500);
}
async function api(route, args = {}) {
  let res;
  try {
    res = await fetch("/api/" + route, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Linkgent-Session": token },
      body: JSON.stringify(args),
    });
  } catch {
    throw new Error(errors.OFFLINE);
  }
  const reply = await res.json();
  if (!res.ok) throw new Error(friendly(reply.error, reply.detail));
  return reply.result;
}
async function act(fn) {
  if (locked) return;
  locked = true;
  $("send").disabled = true;
  try {
    await fn();
  } catch (e) {
    notify(e.message);
  } finally {
    locked = false;
    renderComposer();
    await poll();
  }
}
function action(label, fn, cls = "secondary") {
  const b = el("button", label, cls);
  b.type = "button";
  b.addEventListener("click", () => act(fn));
  return b;
}
function operation(args = {}) {
  return { requestId: crypto.randomUUID(), ...args };
}
function pill(node, text, tone = "") {
  node.textContent = text;
  node.className = "pill" + (tone ? " " + tone : "");
}
function closeMenu() {
  const wasOpen = $("sidebar").classList.contains("shown");
  $("menuBackdrop").hidden = true;
  $("sidebar").classList.remove("shown");
  document.querySelector("main").inert = false;
  $("menu").setAttribute("aria-expanded", "false");
  if (wasOpen && matchMedia("(max-width: 740px)").matches) $("menu").focus({ preventScroll: true });
}
function setView(next, id = null) {
  if (view === "home" || view === "chat") drafts.set(selected || "home", $("prompt").value);
  view = next;
  selected = id;
  viewGeneration++;
  restoreChat = null;
  if (next === "chat") sessionStorage.setItem("linkgent.chat", id);
  else sessionStorage.removeItem("linkgent.chat");
  if (next === "home" || next === "chat") $("prompt").value = drafts.get(id || "home") || "";
  taskRender = "";
  closeMenu();
  for (const name of ["home", "accounts", "task"])
    $(name).hidden = (next === "chat" ? "home" : next) !== name;
  $("welcome").hidden = next === "chat";
  $("home").classList.toggle("is-chat", next === "chat");
  $("toLatest").hidden = true;
  $("chatHeading").hidden = next !== "chat";
  $("messages").hidden = next !== "chat";
  $("modeTabs").hidden = next === "chat";
  $("agent").disabled = next === "chat";
  $("navHome").classList.toggle("current", next !== "accounts");
  $("navAccounts").classList.toggle("current", next === "accounts");
  $("crumb").textContent = { home: "新对话", accounts: "账号连接", chat: "对话", task: "仓库任务" }[
    next
  ];
  if (next === "chat") {
    mode = "chat";
    $("agent").value = "codex-local";
  }
  $("projectForm").hidden = next !== "home" || mode !== "task";
  if (next !== "chat") {
    $("stopChat").hidden = true;
    $("send").hidden = false;
    $("prompt").disabled = false;
  }
  renderComposer();
  recentRender = "";
  if (snapshot) renderRecent();
}
function renderModels() {
  const account = snapshot?.accounts.codex;
  const options = account?.models || [];
  const key = selected || "home";
  const choice =
    modelChoices.get(key) ??
    (view === "chat" ? chat?.model : null) ??
    options.find((m) => m.isDefault)?.model ??
    "";
  const sig = JSON.stringify([options, choice, account?.auth, account?.job]);
  const select = $("model");
  if (sig !== pickerRender) {
    pickerRender = sig;
    const entries = options.map((m) => new Option(m.label + (m.isDefault ? " · 默认" : ""), m.model));
    if (!choice || !options.some((m) => m.isDefault) || !options.some((m) => m.model === choice)) {
      const label = account?.auth === "chatgpt" ? "沿用客户端模型" : "登录后可选";
      entries.unshift(new Option(label, ""));
    }
    if (choice && !options.some((m) => m.model === choice)) {
      const missing = new Option(choice + " · 暂不可用", choice);
      missing.disabled = true;
      entries.push(missing);
    }
    select.replaceChildren(...entries);
    select.value = choice;
  }
  const ag = $("agent").value === "antigravity-interactive";
  const running = view === "chat" && chat?.status === "running";
  $("agentControl").hidden = view === "chat";
  $("modelControl").hidden = ag;
  $("externalModel").hidden = !ag;
  select.disabled = Boolean(running || (!options.length && !choice) || account?.job);
  $("modelNote").hidden =
    ag || account?.auth !== "chatgpt" || Boolean(account?.job) || options.length > 0;
}
function renderComposer() {
  $("modeChat").setAttribute("aria-pressed", String(mode === "chat"));
  $("modeTask").setAttribute("aria-pressed", String(mode === "task"));
  $("projectForm").hidden = view !== "home" || mode !== "task";
  const ag = $("agent").value === "antigravity-interactive";
  const running = view === "chat" && chat?.status === "running";
  const label = running
    ? "补充"
    : mode === "task"
      ? ag
        ? "创建并打开"
        : "启动任务"
      : ag
        ? "在客户端继续"
        : "发送消息";
  $("sendText").textContent = label;
  $("sendText").hidden = label === "发送消息";
  $("send").title = running ? "向当前回复补充说明" : label;
  $("send").setAttribute("aria-label", $("send").title);
  $("stopChat").hidden = !running;
  $("send").hidden = false;
  $("send").disabled = locked || !$("prompt").value.trim() || Boolean(running && !chat.activeRequest);
  $("chatStatus").textContent = running ? "正在回复，可继续补充" : "";
  $("welcomeTitle").textContent = mode === "task" ? "要在哪个仓库工作？" : "今天想聊什么？";
  if (view === "home") $("crumb").textContent = mode === "task" ? "新仓库任务" : "新对话";
  $("prompt").placeholder = running
    ? "给当前回复补充说明…"
    : mode === "task"
      ? "描述任务和期望的结果…"
      : view === "chat"
        ? "继续对话…"
        : "输入消息…";
  renderModels();
}
function renderRecent() {
  const list = snapshot.recent;
  const sign = JSON.stringify([selected, list.map((i) => [i.id, i.title, i.state || i.status])]);
  if (sign === recentRender) return;
  recentRender = sign;
  const host = $("recentList");
  host.replaceChildren();
  if (!list.length) {
    host.append(el("small", "会话将显示在这里", "recent-empty"));
    return;
  }
  for (const item of list) {
    const b = el(
      "button",
      item.title || "新会话",
      "recent-btn" + (item.id === selected ? " current" : ""),
    );
    b.title = item.title;
    b.onclick = () =>
      act(async () => {
        if (item.kind === "task") {
          const r = await api("task/get", { id: item.id });
          setView("task", item.id);
          renderTask(r);
        } else {
          const c = await api("chat/get", { id: item.id });
          openChat(c);
        }
      });
    host.append(b);
  }
}
function renderAccounts() {
  const a = snapshot.accounts.codex,
    g = snapshot.accounts.antigravity;
  const signed = a.auth === "chatgpt",
    checking = a.job === "refresh",
    installing = a.job === "install";
  const checkedAccount = Boolean(a.handshake);
  let label, detail;
  if (a.stopping) {
    label = "正在停止";
    detail = installing ? "正在停止下载并清理临时文件。" : "正在取消本次授权。";
  } else if (installing) {
    label = "下载中";
    detail = "正在下载并校验独立 Codex 运行程序，约 200 MB。";
  } else if (a.job === "login") {
    label = "等待授权";
    detail = "请在 OpenAI 官方授权页继续。";
  } else if (checking || a.status === "checking") {
    label = "检测中";
    detail = "正在查找本机已有的 Codex 并读取账号状态。";
  } else if (signed) {
    label = "已登录";
    detail =
      "可直接使用本机已登录的 ChatGPT 账号。" +
      (a.eligible ? "个人套餐 " + a.plan + "。" : "仓库自动执行还需确认个人订阅。");
  } else if (!a.installed) {
    label = "未找到运行程序";
    detail =
      "Linkgent 暂未找到可调用的 Codex。若已使用新版 ChatGPT 桌面应用，可打开其中的 Codex 后点重新检测。";
  } else if (!checkedAccount) {
    label = "连接异常";
    detail = "已找到本机 Codex，读取登录状态失败。" + friendly(a.status, "请重新检测。");
  } else {
    label = "待登录";
    detail =
      a.auth === "apiKey"
        ? "当前 Codex 使用 API 认证，可选择已有 ChatGPT 账号授权。"
        : "Codex 需要一次官方授权，可以使用你现有的 ChatGPT 账号。";
  }
  pill($("miniCodex"), label, signed && !a.job ? "good" : "");
  pill($("codexStatus"), label, signed && !a.job ? "good" : "");
  const glabel = g.confirmed ? "用户已确认" : g.installed ? "已检测到" : "待安装";
  pill($("miniAg"), glabel, g.confirmed ? "good" : "");
  pill($("agStatus"), glabel, g.confirmed ? "good" : "");
  $("codexDetail").textContent = a.error ? friendly(a.error, detail) : detail;
  const canInstall = !checkedAccount && !a.job;
  $("codexConnect").hidden = Boolean(a.job);
  $("codexConnect").textContent = canInstall
    ? "下载独立 Codex（约 200 MB）"
    : signed
      ? "使用当前账号"
      : "使用 ChatGPT 登录";
  $("codexConnect").className = canInstall ? "secondary" : "primary";
  $("switchCodex").hidden = !signed || Boolean(a.job);
  $("refresh").disabled = Boolean(a.job);
  $("stopAccount").hidden = !installing && a.job !== "login";
  $("stopAccount").disabled = Boolean(a.stopping);
  $("stopAccount").textContent = installing ? "停止下载" : "取消登录";
  $("authLink").hidden = !a.url;
  if (a.url) $("authLink").href = a.url;
  else $("authLink").removeAttribute("href");
  $("installProgress").hidden = a.job !== "install";
  if (Number.isFinite(a.percent)) $("installProgress").value = a.percent;
  else $("installProgress").removeAttribute("value");
  $("agDetail").textContent = g.confirmed
    ? "你已确认在此设备的官方客户端登录。账号切换在客户端内完成。"
    : g.installed
      ? "打开 Antigravity，在客户端登录 Google 账号，然后在此确认。"
      : "安装 Antigravity 后重新检测，或指定已有客户端的位置。";
  $("agConnect").hidden = !g.installed;
  $("agConnect").textContent = g.confirmed ? "打开 Antigravity ↗" : "打开客户端登录 ↗";
  $("agConfirm").hidden = !g.opened || g.confirmed;
  $("agDownload").hidden = g.installed;
  $("version").textContent = "Linkgent " + snapshot.version;
  renderModels();
}
function openChat(c) {
  const switched = view !== "chat" || selected !== c.id;
  chat = c;
  if (switched) {
    $("messages").replaceChildren();
    turnRender = "";
  }
  setView("chat", c.id);
  renderChat(c);
  if (switched) scrollLatest();
}
function atLatest() {
  const host = $("messages");
  return host.scrollHeight - host.clientHeight - host.scrollTop < 64;
}
function scrollLatest() {
  const host = $("messages");
  host.scrollTop = host.scrollHeight;
  $("toLatest").hidden = true;
}
function renderChat(c) {
  chat = c;
  $("chatHeading").textContent = $("crumb").textContent = c.title;
  const running = c.status === "running";
  renderComposer();
  const sig = JSON.stringify([c.messages, c.status, c.error]);
  if (sig === turnRender) return;
  turnRender = sig;
  const host = $("messages");
  const follow = atLatest();
  host.querySelector(".error-msg")?.remove();
  const existing = new Map(Array.from(host.children, (node) => [node.dataset.key, node]));
  let parent = "";
  for (const [index, m] of c.messages.entries()) {
    const user = m.role === "user";
    if (user && !m.steers) parent = m.request;
    const key = user ? "user:" + m.request : "reply:" + parent;
    let node = existing.get(key);
    if (!node) {
      node = el("article", undefined, "message " + (user ? "user" : "agent"));
      node.dataset.key = key;
      node.append(el("small", "", user && !m.steers ? "sr-only" : ""), el("p"));
    }
    if (node !== host.children[index]) host.insertBefore(node, host.children[index] || null);
    const name = user ? (m.steers ? "补充" : "你") : m.model ? "Codex · " + m.model : "Codex";
    if (node.firstChild.textContent !== name) node.firstChild.textContent = name;
    const text =
      m.text || (running && index === c.messages.length - 1 ? "正在回复…" : "本回合没有文本回复。");
    if (node.lastChild.textContent !== text) node.lastChild.textContent = text;
  }
  if (c.error) {
    const error = el("div", undefined, "error-msg");
    if (c.error === "AUTH_REQUIRED") {
      error.append(
        el("p", "Codex 要求重新授权，请在账号连接中登录后继续。"),
        action("前往账号连接", accountScreen, "text-btn"),
      );
    } else error.textContent = friendly(c.error);
    host.append(error);
  }
  if (follow) scrollLatest();
  else $("toLatest").hidden = atLatest();
}
function modal(title, nodes, buttons = []) {
  $("modalTitle").textContent = title;
  $("modalBody").replaceChildren(...nodes);
  $("modalActions").replaceChildren(...buttons);
  if (!$("modal").open) $("modal").showModal();
}
function closeModal() {
  $("modal").close();
}
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    notify("已复制。");
  } catch {
    modal("复制内容", [el("pre", text)]);
  }
}
function accountScreen() {
  if (view !== "accounts") returnToChat = view === "chat" ? selected : null;
  $("backHome").textContent = returnToChat ? "← 返回对话" : "← 返回工作台";
  setView("accounts");
}
async function leaveAccounts() {
  if (returnToChat) {
    const id = returnToChat;
    const c = await api("chat/get", { id });
    openChat(c);
  } else setView("home");
}
function mustConnect(profile) {
  if (!snapshot) {
    notify("正在连接本机服务。");
    return true;
  }
  const a = snapshot.accounts;
  if (
    (profile === "codex-local" && a.codex.auth !== "chatgpt") ||
    (profile === "antigravity-interactive" && !a.antigravity.confirmed)
  ) {
    accountScreen();
    notify("请先连接所选账号。你的草稿仍保留在工作台。");
    return true;
  }
  return false;
}
async function inspectRepo() {
  const path = $("repoPath").value.trim();
  if (!path) throw new Error("请选择或输入本地仓库路径。");
  const generation = ++repoGeneration;
  const r = await api("repo/inspect", { path });
  if (generation !== repoGeneration) return false;
  project = r;
  $("repoPath").value = r.path;
  $("repoBaseline").textContent = "基线 " + r.baseRef + " · " + r.baseSha.slice(0, 12);
  $("gateForm").hidden = false;
  $("gateChoice").replaceChildren(
    ...r.gates.map((g) => new Option("已锁定验收 · " + g, g)),
    new Option("自定义验收命令", ""),
  );
  $("gateCommand").hidden = Boolean($("gateChoice").value);
  return true;
}
async function submit() {
  const prompt = $("prompt").value.trim();
  if (!prompt) {
    $("prompt").focus();
    return;
  }
  const profile = $("agent").value;
  if (mustConnect(profile)) return;
  const model = profile === "codex-local" ? $("model").value || null : null;
  const steering = view === "chat" && chat?.status === "running";
  if (!steering && model && !snapshot.accounts.codex.models?.some((m) => m.model === model))
    throw new Error(errors.MODEL_UNAVAILABLE);
  if (mode === "chat" && profile === "antigravity-interactive") {
    await api("antigravity/open");
    modal(
      "在 Antigravity 中继续",
      [el("p", "官方客户端已打开。将这段需求粘贴到客户端，并亲自发起对话。"), el("pre", prompt)],
      [action("复制需求", () => copyText(prompt), "primary")],
    );
    return;
  }
  if (mode === "task") {
    if (!snapshot.git) throw new Error("仓库任务需要本机安装 Git。");
    if (!project && !(await inspectRepo())) return;
    const gate = $("gateChoice").value,
      command = $("gateCommand").value.trim();
    if (!gate && !command) {
      $("gateCommand").focus();
      throw new Error("请填写用于验证本次修改的命令。");
    }
    const owned = $("owned")
      .value.split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const r = await api(
      "task/new",
      operation({
        prompt,
        profile,
        model,
        repo: project.path,
        baseSha: project.baseSha,
        gate,
        command,
        owned,
      }),
    );
    $("prompt").value = "";
    setView("task", r.id);
    renderTask(r);
    if (r.launchError) notify(friendly(r.launchError));
    return;
  }
  if (steering && !chat.activeRequest) return;
  const id = view === "chat" ? selected : null;
  const params = steering ? { id, prompt, activeRequest: chat.activeRequest } : { id, prompt, model };
  const fingerprint = JSON.stringify(params);
  if (retryMessage?.fingerprint !== fingerprint)
    retryMessage = { fingerprint, args: operation(params) };
  const generation = viewGeneration;
  const c = await api(steering ? "chat/steer" : "chat/send", retryMessage.args);
  retryMessage = null;
  if (generation !== viewGeneration) return;
  if ($("prompt").value.trim() === prompt) $("prompt").value = "";
  if (id) {
    viewGeneration++;
    renderChat(c);
  } else {
    drafts.set(c.id, $("prompt").value);
    openChat(c);
  }
  scrollLatest();
  $("prompt").focus({ preventScroll: true });
}
function taskOp(t, route, extra = {}) {
  return api("task/" + route, operation({ id: t.id, ...extra }));
}
function applyTask(r) {
  if (view === "task" && r.id === selected) renderTask(r);
  if (r.launchError) notify(friendly(r.launchError));
}
function renderTask(t) {
  task = t;
  const sign = JSON.stringify(t);
  if (sign === taskRender) return;
  taskRender = sign;
  $("taskTitle").textContent = t.title;
  $("taskRepo").textContent = t.repoPath;
  $("taskPrompt").textContent = t.prompt;
  $("taskBase").textContent =
    "基线 " +
    t.baseSha.slice(0, 12) +
    " · 范围 " +
    t.owned.join(", ") +
    (t.model ? " · Codex 模型 " + t.model : "");
  pill(
    $("taskState"),
    states[t.state] || t.state,
    t.state === "DONE" ? "good" : t.state === "WAITING_USER" ? "warn" : "",
  );
  $("taskReason").textContent = t.reason
    ? friendly(t.reason)
    : {
        DONE: "已批准的候选已进入本地 linkgent/integration 分支。",
        RUNNING: "Codex 正在独立副本中执行。",
        READY: "任务已就绪。",
        VERIFYING: "正在对冻结的候选运行验收。",
        MERGING: "正在更新本地集成分支。",
        CANCELLED: "此任务已取消。",
      }[t.state] || "等待本机工作进程。";
  $("handoffCard").hidden = !t.handoff;
  if (t.handoff) $("handoffPath").textContent = t.handoff.directory;
  const controls = $("taskControls");
  controls.replaceChildren();
  const terminal = ["DONE", "FAILED", "CANCELLED"].includes(t.state);
  const resumable = [
    "AUTH_REQUIRED",
    "ISOLATION_UNAVAILABLE",
    "TURN_ENDED_WITHOUT_SUBMIT",
    "PROVIDER_TIMEOUT",
    "PROVIDER_ERROR",
    "MCP_UNAVAILABLE",
    "PROTOCOL_ERROR",
    "APP_SERVER_EXIT",
    "PROCESS_EXIT",
    "LEASE_EXPIRED",
    "RECOVERED_CHECKPOINT",
    "PERMISSION_DENIED",
    "GATE_INFRA_ERROR",
    "WRITER_UNCONFIRMED",
  ];
  if (t.state === "READY" || resumable.includes(t.reason))
    controls.append(
      action(
        "用 Codex 继续",
        async () => {
          if (!mustConnect("codex-local")) applyTask(await taskOp(t, "resume"));
        },
        "primary",
      ),
    );
  if (
    (["READY", "RUNNING", "COOLDOWN_WAIT"].includes(t.state) || resumable.includes(t.reason)) &&
    !t.handoff
  )
    controls.append(
      action("交给 Antigravity", async () => {
        if (!mustConnect("antigravity-interactive")) applyTask(await taskOp(t, "export"));
      }),
    );
  if (t.reason === "REVIEW_REQUIRED")
    controls.append(action("审查候选改动", () => review(t), "primary"));
  if (["REF_CHECKED_OUT", "MERGE_DIVERGED", "BASE_MOVED"].includes(t.reason))
    controls.append(action("重新核对集成状态", async () => applyTask(await taskOp(t, "reconcile"))));
  for (const d of t.decisions.filter((d) => d.kind !== "REVIEW_REQUIRED"))
    controls.append(action("处理待决事项", () => decision(t, d)));
  if (!terminal && t.state !== "MERGING" && t.reason !== "MERGE_DIVERGED")
    controls.append(
      action(
        "取消任务",
        () =>
          modal(
            "取消这项任务？",
            [el("p", t.title)],
            [
              action(
                "确认取消",
                async () => {
                  applyTask(await taskOp(t, "cancel"));
                  closeModal();
                },
                "primary",
              ),
            ],
          ),
        "text-btn",
      ),
    );
  $("gateCard").hidden = !t.gate;
  if (t.gate) {
    const out = $("checks");
    out.replaceChildren(
      el(
        "p",
        ({ passed: "通过", failed: "失败", infra_error: "验证环境异常" }[t.gate.status] ||
          t.gate.status) +
          " · " +
          (t.gate.candidateSha || "").slice(0, 12),
      ),
    );
    for (const c of t.gate.checks || [])
      out.append(el("div", (c.passed ? "✓ " : "× ") + c.name, "check"));
  }
  $("events").replaceChildren(
    ...t.events.slice(-12).map((e) => {
      const row = el("li");
      row.append(
        el(
          "time",
          new Date(e.at * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }),
        ),
        document.createTextNode(
          e.kind === "state" ? states[e.data.state] || e.data.state : eventNames[e.kind] || e.kind,
        ),
      );
      return row;
    }),
  );
}
async function review(t) {
  const d = await api("task/diff", { id: t.id });
  const decide = async (choice) => {
    applyTask(await taskOp(t, "review", { candidate: d.candidate, decision: choice }));
    closeModal();
  };
  modal(
    "审查候选改动",
    [
      el("p", "候选 " + d.candidate),
      el("pre", d.text || "没有文本差异。"),
      ...(d.truncated ? [el("p", "页面展示前 64 KB，请在本地检查完整差异。")] : []),
    ],
    [
      action("要求修改", () => decide("request-changes")),
      action("批准此候选", () => decide("approve"), "primary"),
    ],
  );
}
function decision(t, d) {
  const choose = async (answer) => {
    applyTask(await taskOp(t, "decision", { item: d.id, version: d.version, decision: answer }));
    closeModal();
  };
  modal(
    "处理待决事项",
    [el("p", friendly(d.kind)), el("pre", JSON.stringify(d.data, null, 2))],
    [action("拒绝", () => choose("reject")), action("批准", () => choose("approve"), "primary")],
  );
}
async function preview(t) {
  const h = t.handoff.handoffId;
  const p = await taskOp(t, "preview", { handoff: h });
  const lines = Object.entries(p.returnedChanges)
    .map(([k, v]) => v + "  " + k)
    .join("\n");
  const submitImport = async (how) => {
    if (how === "resume" && mustConnect("codex-local")) {
      closeModal();
      return;
    }
    applyTask(await taskOp(t, "import", { handoff: h, action: how, digest: p.digest }));
    closeModal();
  };
  modal(
    "确认交回这份快照",
    [
      el("p", "请先保存并停止官方客户端的编辑，再确认以下改动。"),
      el("pre", lines || "相对导出副本没有新的文件差异。"),
      el("small", "快照摘要 " + p.digest),
    ],
    [
      action("交回并启动 Codex", () => submitImport("resume")),
      action("交回并验收", () => submitImport("verify"), "primary"),
    ],
  );
}
let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    snapshot = await api("state");
    $("serverStatus").classList.add("online");
    $("serverStatus").replaceChildren(el("i"), document.createTextNode("本机服务在线"));
    renderAccounts();
    renderRecent();
    if (restoreChat) {
      const saved = restoreChat;
      restoreChat = null;
      const generation = viewGeneration;
      if (snapshot.recent.some((item) => item.kind === "chat" && item.id === saved)) {
        const c = await api("chat/get", { id: saved });
        if (generation === viewGeneration) openChat(c);
      }
    }
    const generation = viewGeneration,
      id = selected;
    if (view === "chat" || view === "task") {
      const kind = view;
      const value = await api(kind + "/get", { id });
      if (generation === viewGeneration && id === selected) {
        if (kind === "chat") renderChat(value);
        else renderTask(value);
      }
    }
  } catch (e) {
    $("serverStatus").classList.remove("online");
    $("serverStatus").textContent = token ? "服务未连接" : "请从启动器打开";
    if (!snapshot) $("repoBaseline").textContent = e.message;
  } finally {
    polling = false;
  }
}
bind("menu", () => {
  const shown = $("sidebar").classList.toggle("shown");
  $("menu").setAttribute("aria-expanded", String(shown));
  $("menuBackdrop").hidden = !shown;
  document.querySelector("main").inert = shown;
  if (shown) $("newWork").focus();
});
matchMedia("(max-width: 740px)").addEventListener("change", closeMenu);
bind("menuBackdrop", closeMenu);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeMenu();
});
document.querySelector(".brand").onclick = (e) => {
  e.preventDefault();
  setView("home");
};
bind("newWork", () => {
  setView("home");
  mode = "chat";
  $("prompt").value = "";
  modelChoices.delete("home");
  renderComposer();
  $("prompt").focus();
});
for (const id of ["navAccounts", "manageAccounts", "quickCodex", "quickAg"]) bind(id, accountScreen);
bind("navHome", () => setView("home"));
bind("backHome", () => act(leaveAccounts));
bind("modeChat", () => {
  mode = "chat";
  renderComposer();
});
bind("modeTask", () => {
  mode = "task";
  renderComposer();
});
$("agent").onchange = renderComposer;
$("model").onchange = () => {
  modelChoices.set(selected || "home", $("model").value);
  renderComposer();
};
bind("reloadModels", () => act(() => api("accounts/refresh")));
bind("toLatest", scrollLatest);
$("messages").addEventListener("scroll", () => {
  $("toLatest").hidden = view !== "chat" || atLatest();
});
$("prompt").addEventListener("input", renderComposer);
$("composer").onsubmit = (e) => {
  e.preventDefault();
  act(submit);
};
$("prompt").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.altKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!$("send").disabled) act(submit);
  }
};
bind("codexConnect", () =>
  act(() => {
    const a = snapshot.accounts.codex;
    if (a.auth === "chatgpt") return leaveAccounts();
    return api(a.handshake ? "codex/login" : "codex/install");
  }),
);
bind("switchCodex", () => act(() => api("codex/login")));
bind("stopAccount", () =>
  act(() =>
    api(snapshot.accounts.codex.job === "install" ? "codex/cancel-install" : "codex/cancel-login"),
  ),
);
bind("refresh", () => act(() => api("accounts/refresh")));
bind("agConnect", () => act(() => api("antigravity/open")));
bind("agConfirm", () => act(() => api("antigravity/confirm")));
bind("agLocate", () => {
  const i = el("input");
  i.id = "agPath";
  i.placeholder = "Antigravity 应用的完整路径";
  const label = el("label", "应用路径");
  label.htmlFor = i.id;
  modal(
    "指定官方客户端",
    [label, i],
    [
      action(
        "使用此位置",
        async () => {
          await api("antigravity/locate", { path: i.value });
          closeModal();
        },
        "primary",
      ),
    ],
  );
});
bind("browseRepo", () =>
  act(async () => {
    const r = await api("repo/choose");
    if (r.path) {
      $("repoPath").value = r.path;
      await inspectRepo();
    } else {
      $("repoPath").focus();
      notify("也可以直接输入仓库路径，再点读取。");
    }
  }),
);
bind("loadRepo", () => act(inspectRepo));
$("repoPath").oninput = () => {
  project = null;
  repoGeneration++;
  $("gateForm").hidden = true;
  $("repoBaseline").textContent = "读取目录后显示已提交的基线。";
};
$("gateChoice").onchange = () => {
  $("gateCommand").hidden = Boolean($("gateChoice").value);
};
bind("stopChat", () => act(() => api("chat/stop", { id: chat.id })));
bind("reopen", () => act(async () => applyTask(await taskOp(task, "reopen"))));
bind("copyBrief", () =>
  act(async () => {
    const r = await api("task/brief", { id: task.id });
    await copyText(r.text);
  }),
);
bind("preview", () => act(() => preview(task)));
bind("closeModal", closeModal);
renderComposer();
if (!token) notify(errors.SESSION_REQUIRED);
(async function refreshLoop() {
  await poll();
  setTimeout(
    refreshLoop,
    document.hidden ? 5000 : view === "chat" && chat?.status === "running" ? 450 : 1600,
  );
})();
