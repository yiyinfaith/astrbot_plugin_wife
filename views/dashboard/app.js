import { CustomSelect } from "./custom-select.js?v=1.0.0-4";

const bridge = window.AstrBotPluginView;
const $ = (id) => document.getElementById(id);
const OTHER = "other"; // 黑名单范围里的「其他群」
const VIEWS = {
  overview: ["总览", "今天的配对情况和各群数据"],
  pairs: ["配对列表", "查看各群今天和以前的配对"],
  blacklist: ["黑名单", "名单里的人不会被抽到、许愿或强娶，也不能自己抽"],
  reset: ["数据重置", "每天零点会自动重新配对，平时不用手动重置"],
};
const RESETS = [
  ["pairs", "今日配对", "解除今天的配对，大家可以重新抽取"],
  ["usage", "互动次数", "恢复许愿、强娶和锁定的次数"],
  ["cooling", "冷静期", "分手的人马上可以再次配对"],
  ["breakups", "分手记录", "清空分手次数，并解除超限屏蔽"],
  ["history", "往日配对", "删除今天以前的配对记录，只影响本页面的查看和统计"],
];

const state = { view: "overview", groups: [], group: "", day: "", q: "", page: 1, run: 0 };
const selects = {};

/** 建元素：文字都走 textContent，群友的昵称不会被当成 HTML。 */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== false && value !== undefined) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const groupName = (id) => state.groups.find((group) => group.id === id)?.name || "";
const groupLabel = (id) => (groupName(id) ? `${groupName(id)}（${id}）` : `群 ${id}`);
const empty = (text) => el("p", { class: "empty" }, text);

function time(seconds) {
  const date = new Date(seconds * 1000);
  const two = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

let snackbarTimer;
function notify(message, error = false) {
  $("snackbar").textContent = message;
  $("snackbar").className = `snackbar${error ? " error" : ""}`;
  clearTimeout(snackbarTimer);
  snackbarTimer = setTimeout(() => $("snackbar").classList.add("hidden"), 4000);
}

function fill(select, options, value) {
  select.replaceChildren(...options.map(([key, label]) => el("option", { value: key }, label)));
  select.value = options.some(([key]) => key === value) ? value : options[0][0];
  selects[select.id].sync();
}

// ---------- 总览 ----------

async function loadOverview() {
  const { today, stats, groups } = await bridge.apiGet("overview", {});
  state.groups = groups;
  $("m-pairs").textContent = `${stats.pairs} 对`;
  $("m-pairs-note").textContent = `${stats.groups} 个群，累计 ${stats.all_pairs} 对`;
  $("m-moves").textContent = `${stats.wishes + stats.robs} 对`;
  $("m-moves-note").textContent = `许愿 ${stats.wishes}，强娶 ${stats.robs}，已锁定 ${stats.locked}`;
  $("m-breakups").textContent = `${stats.breakups} 次`;
  $("m-breakups-note").textContent = `累计 ${stats.all_breakups} 次`;
  $("m-cooling").textContent = `${stats.cooling} 对`;
  $("m-cooling-note").textContent = `超限屏蔽 ${stats.blocks} 人，黑名单 ${stats.blacklist} 条`;
  if (state.view === "overview") $("hint").textContent = `${VIEWS.overview[1]}，今天是 ${today}`;
  const figure = (label, value) => el("div", { class: "figure" }, el("small", {}, label), el("strong", {}, String(value)));
  $("groups").replaceChildren(...groups.map((group) => el("div", { class: "row group-row" },
    el("div", { class: "who" }, el("strong", {}, group.name || `群 ${group.id}`),
      el("small", { title: group.id }, `${group.name ? `${group.id}，` : ""}${group.last_day ? `最近配对 ${group.last_day}` : "还没有配对"}`)),
    figure("今日配对", group.today), figure("今日分手", group.breakups), figure("冷静期", group.cooling), figure("累计配对", group.total),
    el("div", { class: "actions" },
      el("button", { type: "button", class: "btn line", onclick: () => showPairs(group) }, "查看配对"),
      el("button", { type: "button", class: "btn line warn", onclick: () => show("reset", { resetGroup: group.id }) }, "重置")))));
  if (!groups.length) $("groups").append(empty("还没有群玩过，在群里发送「今日老婆」就会出现在这里"));
}

// ---------- 配对列表 ----------

function showPairs(group) {
  Object.assign(state, { group: group.id, day: group.today ? "" : group.last_day || "", q: "", page: 1 });
  $("pair-search").value = "";
  show("pairs");
}

async function loadPairs() {
  const run = ++state.run;
  const { group, day, q, page } = state;
  const data = await bridge.apiGet("pairs", { group, day, q, page });
  if (run !== state.run) return; // 筛选条件又变了，等新的结果
  const gone = { day: day && !data.days.includes(day), group: group && !state.groups.some(({ id }) => id === group) };
  if (gone.day || gone.group) { // 选着的日期或群已经被重置清掉，改回默认再查
    Object.assign(state, { day: gone.day ? "" : day, group: gone.group ? "" : group, page: 1 });
    return loadPairs();
  }
  state.page = data.page;
  fill($("pair-group"), [["", "全部群"], ...state.groups.map(({ id }) => [id, groupLabel(id)])], group);
  fill($("pair-day"), data.days.map((value) => [value, value === data.today ? `今天（${value}）` : value]), day || data.today);
  $("pair-count").textContent = `共 ${data.total} 对`;
  const person = ({ id, name }) => el("div", { class: "who" }, el("strong", { title: name }, name), el("small", { title: id }, id));
  $("pairs").replaceChildren(...data.items.map((pair) => {
    const heart = el("span", { "aria-hidden": "true" });
    heart.innerHTML = '<svg class="heart" viewBox="0 0 24 24"><path d="M12 21S3 15.800 3 9.200A4.900 4.900 0 0 1 12 6.400a4.900 4.900 0 0 1 9 2.800C21 15.800 12 21 12 21z"/></svg>';
    return el("div", { class: "row pair-row" }, person(pair.a), heart, person(pair.b),
      el("div", { class: "who place" }, el("strong", {}, pair.group.name || `群 ${pair.group.id}`), el("small", {}, pair.at ? time(pair.at) : pair.group.id)),
      el("div", { class: "badges" }, el("span", { class: `badge ${pair.kind}` }, pair.kind_name), pair.locked ? el("span", { class: "badge locked" }, "已锁定") : null));
  }));
  if (!data.items.length) $("pairs").append(empty(q || group ? "没有符合条件的配对" : "这一天还没有配对"));
  $("pager").classList.toggle("hidden", data.pages <= 1);
  $("page").textContent = `${data.page} / ${data.pages}`;
  $("prev").disabled = data.page <= 1;
  $("next").disabled = data.page >= data.pages;
}

function filterPairs(changes) {
  Object.assign(state, { page: 1 }, changes);
  attempt(loadPairs);
}

// ---------- 黑名单 ----------

async function loadBlacklist() {
  const { items } = await bridge.apiGet("blacklist", {});
  fill($("ban-scope"), [["", "所有群"], ...state.groups.map(({ id }) => [id, groupLabel(id)]), [OTHER, "其他群…"]], $("ban-scope").value);
  toggleOther();
  $("ban-title").textContent = `名单（${items.length}）`;
  $("bans").replaceChildren(...items.map((item) => el("div", { class: "row ban-row" },
    el("div", { class: "who" }, el("strong", { title: item.user }, item.user), el("small", {}, item.group ? "只在一个群生效" : "对所有群生效")),
    el("div", { class: "who" }, el("strong", {}, item.group ? groupLabel(item.group) : "所有群")),
    el("div", { class: "muted" }, item.source === "config" ? "来自插件配置" : `添加于 ${time(item.at)}`),
    el("button", { type: "button", class: "btn line warn", onclick: () => askUnban(item) }, "移除"))));
  if (!items.length) $("bans").append(empty("名单是空的，QQ 群管家和机器人不用添加，始终不参与"));
}

const toggleOther = () => $("ban-group-field").classList.toggle("hidden", $("ban-scope").value !== OTHER);

async function addBan(event) {
  event.preventDefault();
  const scope = $("ban-scope").value;
  const user = $("ban-user").value.trim();
  const group = scope === OTHER ? $("ban-group").value.trim() : scope;
  if (scope === OTHER && !group) return notify("请填写群号", true);
  $("ban-add").disabled = true;
  await attempt(async () => {
    await bridge.apiPost("blacklist/add", { user, group });
    $("ban-user").value = "";
    notify(`已添加 ${user}`);
    await loadBlacklist();
  });
  $("ban-add").disabled = false;
}

function askUnban({ user, group, source }) {
  ask({
    title: `移除 ${user}？`, ok: "移除",
    text: `移除后，TA 在${group ? `${groupLabel(group)} ` : "所有群"}可以重新参与${source === "config" ? "，插件配置里的这一条也会删掉" : ""}`,
    run: async () => {
      await bridge.apiPost("blacklist/remove", { user, group });
      notify(`已移除 ${user}`);
      await loadBlacklist();
    },
  });
}

// ---------- 数据重置 ----------

async function loadReset(group) {
  fill($("reset-group"), [["", "所有群"], ...state.groups.map(({ id }) => [id, groupLabel(id)])], group ?? $("reset-group").value);
}

function askReset(event) {
  event.preventDefault();
  const chosen = RESETS.filter(([key]) => $(`reset-${key}`).checked);
  if (!chosen.length) return notify("请先勾选要重置的内容", true);
  const group = $("reset-group").value;
  const place = group ? groupLabel(group) : "所有群";
  ask({
    title: `重置${group ? " " : ""}${place}${group ? " " : ""}的数据？`, ok: "重置",
    text: `将清空：${chosen.map(([, name]) => name).join("、")}。清空后不能恢复`,
    run: async () => {
      const { removed } = await bridge.apiPost("reset", { scopes: chosen.map(([key]) => key), group, all: !group });
      for (const [key] of RESETS) $(`reset-${key}`).checked = false;
      notify(removed ? `已重置，清理了 ${removed} 条记录` : "没有需要清理的记录");
      await loadOverview();
    },
  });
}

// ---------- 弹窗 ----------

let asking = null;
let returnFocus = null;

function ask(options) {
  asking = options;
  returnFocus = document.activeElement;
  $("confirm-title").textContent = options.title;
  $("confirm-text").textContent = options.text;
  $("confirm-ok").textContent = options.ok;
  $("confirm").classList.remove("hidden");
  $("confirm-cancel").focus();
}

function closeConfirm() {
  asking = null;
  $("confirm").classList.add("hidden");
  returnFocus?.focus();
}

async function runConfirm() {
  $("confirm-ok").disabled = true;
  await attempt(asking.run);
  $("confirm-ok").disabled = false;
  closeConfirm();
}

function trapFocus(event) {
  if (!asking) return;
  if (event.key === "Escape") closeConfirm();
  if (event.key !== "Tab") return;
  event.preventDefault();
  (document.activeElement === $("confirm-cancel") ? $("confirm-ok") : $("confirm-cancel")).focus();
}

// ---------- 启动 ----------

async function attempt(action) {
  try {
    await action();
  } catch (error) {
    notify(error?.message || "操作失败，请稍后重试", true);
  }
}

const LOADERS = { overview: loadOverview, pairs: loadPairs, blacklist: loadBlacklist, reset: loadReset };

async function show(view, { resetGroup } = {}) {
  state.view = view;
  for (const button of $("nav").children) {
    button.classList.toggle("active", button.dataset.view === view);
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const name of Object.keys(VIEWS)) $(`view-${name}`).classList.toggle("hidden", name !== view);
  [$("title").textContent, $("hint").textContent] = VIEWS[view];
  await attempt(() => LOADERS[view](resetGroup));
}

async function refresh() {
  $("refresh").disabled = true;
  await attempt(async () => {
    await loadOverview(); // 各板块的群列表都来自这里
    if (state.view !== "overview") await LOADERS[state.view]();
  });
  $("refresh").disabled = false;
}

function bind() {
  for (const id of ["pair-group", "pair-day", "ban-scope", "reset-group"]) selects[id] = new CustomSelect($(id), { alignRight: id === "pair-day" });
  $("reset-options").append(...RESETS.map(([key, name, text]) => el("label", { class: "option" },
    el("input", { type: "checkbox", id: `reset-${key}` }), el("span", {}, el("strong", {}, name), el("span", { class: "muted" }, text)))));
  $("nav").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button) show(button.dataset.view);
  });
  $("refresh").addEventListener("click", refresh);
  let typing;
  $("pair-search").addEventListener("input", (event) => {
    clearTimeout(typing);
    typing = setTimeout(() => filterPairs({ q: event.target.value.trim() }), 300);
  });
  $("pair-group").addEventListener("change", (event) => filterPairs({ group: event.target.value }));
  $("pair-day").addEventListener("change", (event) => filterPairs({ day: event.target.value }));
  $("prev").addEventListener("click", () => filterPairs({ page: state.page - 1 }));
  $("next").addEventListener("click", () => filterPairs({ page: state.page + 1 }));
  $("ban-scope").addEventListener("change", toggleOther);
  $("ban-form").addEventListener("submit", addBan);
  $("reset-form").addEventListener("submit", askReset);
  $("confirm-cancel").addEventListener("click", closeConfirm);
  $("confirm-ok").addEventListener("click", runConfirm);
  $("confirm").addEventListener("click", (event) => event.target === $("confirm") && closeConfirm());
  document.addEventListener("keydown", trapFocus);
}

async function start() {
  bind();
  if (!bridge) return notify("请在 AstrBot 面板里打开这个页面", true);
  await bridge.ready();
  bridge.onContext((context) => {
    if (typeof context?.isDark === "boolean") document.documentElement.dataset.theme = context.isDark ? "dark" : "light";
    document.title = bridge.t("views.dashboard.title", "今日老婆管理");
  });
  await show("overview");
}

start();
