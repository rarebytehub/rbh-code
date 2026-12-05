
import { $, h, icon } from "./util.js";
import { api, ApiError } from "./api.js";
import { Socket } from "./socket.js";
import { Thread } from "./thread.js";
import { Composer } from "./composer.js";
import { Sidebar } from "./sidebar.js";
import { TopBar, Plan } from "./chrome.js";
import { toast, modelPicker, diffDialog, paletteDialog, promptDialog, confirmDialog, dialogOpen } from "./dialogs.js";
import { contextDialog, skillsDialog, toolsDialog, helpDialog, modeMenu, mcpDialog, effortDialog } from "./panels.js";

const NARROW = window.matchMedia("(max-width: 900px)");

const app = {
  state: null, chats: [], chatsEverywhere: 0, commands: [],

  async newChat() { await this.guard(() => api("POST", "/api/chats")); this.closeDrawer(); this.composer.focus(); },
  async openChat(id, workspace) {
    const body = workspace ? { workspace } : undefined;
    await this.guard(() => api("POST", `/api/chats/${encodeURIComponent(id)}/open`, body));
    this.closeDrawer(); this.composer.focus();
  },
  async setMode(mode) { await this.guard(() => api("POST", "/api/mode", { mode })); },
  async undo() {
    const r = await this.guard(() => api("POST", "/api/undo"));
    if (!r) return;
    toast(r.restored.length ? `Restored ${r.restored.join(", ")}` : "No file changes to undo.", r.restored.length ? "ok" : "info");
  },
  showDiff() { diffDialog(); },
  showContext() { if (!dialogOpen()) contextDialog(this); },
  showEffort() { if (!dialogOpen()) effortDialog(this); },
  showSkills() { if (!dialogOpen()) skillsDialog(this); },
  showTools() { if (!dialogOpen()) toolsDialog(); },
  showMcp() { if (!dialogOpen()) mcpDialog(this); },
  showHelp() { if (!dialogOpen()) helpDialog(this); },
  showPalette() { if (this.state && !dialogOpen()) paletteDialog(this); },
  toggleTools() { this.thread.toggleAllTools(); },
  async reloadCommands() {
    try { const c = await api("GET", "/api/commands"); this.commands = c.commands; this.composer.commands = c.commands; } catch {}
  },
  async renameCurrent() {
    const s = this.state;
    if (!s?.session.title) return;
    const title = await promptDialog({ title: "Rename chat", label: "Title", value: s.session.title });
    if (title) await this.guard(() => api("PATCH", `/api/chats/${encodeURIComponent(s.session.id)}`, { title }));
  },
  async clearAllChats() {
    await this.refreshChats();
    const n = this.chatsEverywhere;
    if (!n && this.thread.isEmpty) { toast("There are no chats to clear.", "info"); return; }
    if (this.state?.busy) { toast("Wait for the agent to finish (or stop it) before clearing chats.", "warn"); return; }
    const noun = n === 1 ? "chat" : "chats";
    const ok = await confirmDialog({ title: "Clear all chats?", message: `All ${n} saved ${noun} from every project will be deleted from this machine, not only this project's. This can't be undone. Files the agent changed are not touched.`, confirm: "Delete all", danger: true });
    if (!ok) return;
    const r = await this.guard(() => api("DELETE", "/api/chats"));
    if (r) { toast(`Deleted ${r.deleted} ${r.deleted === 1 ? "chat" : "chats"}.`, "ok"); this.closeDrawer(); this.composer.focus(); }
  },
  runCommand(c) {
    if (c.args) { this.composer.setValue(`/${c.name} `); return; }
    this.composer.setValue(`/${c.name}`, { send: true });
  },
  cycleMode() {
    const modes = this.state.mode_cycle;
    const next = modes[(modes.indexOf(this.state.mode) + 1) % modes.length];
    this.setMode(next);
  },
  toggleTheme() {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("rbhcode-theme", next); } catch {}
  },
  narrow() { return NARROW.matches; },
  sidebarOpen() { const r = $("#app"); return this.narrow() ? r.classList.contains("drawer-open") : !r.classList.contains("side-hidden"); },
  toggleSidebar(force) {
    const root = $("#app");
    const open = force === undefined ? !this.sidebarOpen() : !!force;
    if (this.narrow()) root.classList.toggle("drawer-open", open);
    else {
      root.classList.toggle("side-hidden", !open);
      try { localStorage.setItem("rbhcode-side", open ? "shown" : "hidden"); } catch {}
    }
    if (!open && $("#sidebar").contains(document.activeElement)) this.composer.focus();
    this.syncSidebar();
  },
  closeDrawer() { if (this.narrow() && this.sidebarOpen()) this.toggleSidebar(false); },
  syncSidebar() {
    const open = this.sidebarOpen();
    this.sidebar.setOpen(open);
    this.topbar.setSidebarOpen(open);
  },

  async guard(fn) {
    try { return await fn(); }
    catch (e) { toast(e.message, e instanceof ApiError && e.status === 409 ? "warn" : "error"); return null; }
  },

  async refreshChats() {
    try { this.setChats(await api("GET", "/api/chats")); } catch {}
  },
  setChats({ chats, everywhere }) {
    this.chats = chats; this.chatsEverywhere = everywhere;
    this.sidebar.setChats(chats);
  },
};

const socket = new Socket();
app.socket = socket;
app.sidebar = new Sidebar($("#sidebar"), app);
app.topbar = new TopBar($("#topbar"), app);

const dock = $("#dock");
const planEl = h("div", { class: "plan" });
const composerEl = h("div", { class: "composer-wrap" });
dock.append(planEl, composerEl);
app.plan = new Plan(planEl);

app.thread = new Thread($("#thread"), $("#scroller"), {
  onSuggest: (text, { send = false } = {}) => { app.composer.setValue(text, { send }); },
  onStick: (stick) => { $("#jump").hidden = stick; },
  onAnswer: (id, decision, feedback) => socket.send({ type: "approval", id, decision, feedback }),
  onReply: (id, answer) => socket.send({ type: "answer", id, answer }),
});

app.composer = new Composer(composerEl, {
  toast,
  onSend: (text, ids) => {
    if (text.trim().toLowerCase() === "/clear-chats" && !ids.length) { app.clearAllChats(); return true; }
    if (!socket.online) { toast("Not connected to the server yet.", "warn"); return false; }
    socket.send({ type: "send", text, attachments: ids });
    app.thread.scrollEnd();
    return true;
  },
  onCancel: () => socket.send({ type: "cancel" }),
  onModel: () => modelPicker(app),
  onEffort: () => app.showEffort(),
  onMode: () => app.cycleMode(),
  onModeMenu: (anchor) => modeMenu(anchor, app),
});

$("#jump").addEventListener("click", () => app.thread.scrollEnd());
$("#scrim").addEventListener("click", () => app.closeDrawer());
try { if (localStorage.getItem("rbhcode-side") === "hidden") $("#app").classList.add("side-hidden"); } catch {}
app.syncSidebar();
NARROW.addEventListener("change", () => { $("#app").classList.remove("drawer-open"); app.syncSidebar(); });
$("#scroller").addEventListener("scroll", (e) => $("#topbar").classList.toggle("scrolled", e.target.scrollTop > 4), { passive: true });

function applyState(state) {
  app.state = state;
  app.sidebar.setState(state);
  app.topbar.setState(state);
  app.composer.setState(state);
  app.composer.setBusy(state.busy);
  app.composer.modelNames = app.composer.modelNames || [];
  app.plan.set(state.todos || []);
  app.thread.setBusy(state.busy);
  if (app.thread.isEmpty) app.thread.setWelcome(state);
  document.title = `${state.busy ? "● " : ""}${state.session.title || "New chat"} · RBH Code`;
  const banner = $("#banner");
  const warnings = state.warnings || [];
  banner.hidden = !warnings.length || app._bannerHidden;
  if (!banner.hidden) { banner.replaceChildren(icon("alert", 15), h("span", { text: warnings.join("  ") }), h("button", { type: "button", class: "iconbtn sm", "aria-label": "Dismiss", onclick: () => { app._bannerHidden = true; banner.hidden = true; } }, icon("x", 13))); banner.className = "banner warn"; }
}

async function loadMeta() {
  try {
    const [cmds, chats, models] = await Promise.all([api("GET", "/api/commands"), api("GET", "/api/chats"), api("GET", "/api/models")]);
    app.commands = cmds.commands;
    app.composer.commands = cmds.commands;
    app.composer.modelNames = models.groups.flatMap((g) => g.models);
    app.setChats(chats);
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) showSignedOut();
  }
}

function showSignedOut() {
  const banner = $("#banner");
  banner.className = "banner error"; banner.hidden = false;
  banner.replaceChildren(icon("ban", 15), h("span", { text: "Not signed in. Open the link that `rbhcode web` printed in your terminal (it contains the access token)." }));
}

socket.addEventListener("status", (e) => {
  const status = e.detail;
  app.topbar.setConnection(status);
  const banner = $("#banner");
  if (status === "open") { banner.hidden = true; app._bannerHidden = false; loadMeta(); }
  else if (status === "refused") showSignedOut();
  else { banner.className = "banner info"; banner.hidden = false; banner.replaceChildren(h("span", { class: "spin sm" }), h("span", { text: "Reconnecting to the RBH Code server…" })); }
});

socket.addEventListener("event", (e) => {
  const ev = e.detail;
  switch (ev.type) {
    case "snapshot": {
      app.thread.reset();
      app.thread.loadMessages(ev.messages);
      applyState(ev.state);
      app.thread.clockSkew = ev.now ? Date.now() - ev.now : 0;
      app.thread.replaying = true;
      for (const r of ev.replay) app.thread.apply(r);
      app.thread.replaying = false;
      app.thread.scrollEnd();
      break;
    }
    case "state": applyState(ev.state); break;
    case "chats_changed": app.refreshChats(); break;
    case "pong": break;
    case "dropped": location.reload(); break;
    default:
      app.thread.apply(ev);
      if (ev.type === "turn_end" && document.hidden) document.title = "✓ Done · RBH Code";
      if (ev.type === "turn_end") api("GET", "/api/commands").then((c) => { app.commands = c.commands; app.composer.commands = c.commands; }).catch(() => {});
  }
});

const typing = (el) => el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);

document.addEventListener("keydown", (e) => {
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); app.showPalette(); return; }
  if (mod && e.key === ".") { e.preventDefault(); app.showContext(); return; }
  if (e.altKey && !mod && e.code === "KeyT") { e.preventDefault(); if (!dialogOpen()) app.toggleTools(); return; }
  if (mod && e.key === "/") { e.preventDefault(); if (!dialogOpen()) modelPicker(app); return; }
  if (mod && e.key.toLowerCase() === "b") { e.preventDefault(); if (!dialogOpen()) app.toggleSidebar(); return; }
  if (mod && e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); if (!dialogOpen()) app.newChat(); return; }
  if (dialogOpen()) return;
  if (e.key === "Escape" && app.narrow() && app.sidebarOpen()) { e.preventDefault(); app.toggleSidebar(false); return; }
  const asked = app.thread.pendingQuestion;
  if (e.key === "Escape" && asked) { e.preventDefault(); socket.send({ type: "answer", id: asked.id, answer: null }); return; }
  if (e.key === "Escape" && app.state?.busy) { socket.send({ type: "cancel" }); return; }
  if (typing(document.activeElement) || mod || e.altKey) return;
  if (asked && /^[1-9]$/.test(e.key) && asked.ev.options?.[Number(e.key) - 1] !== undefined) {
    e.preventDefault(); socket.send({ type: "answer", id: asked.id, answer: asked.ev.options[Number(e.key) - 1] }); return;
  }
  const pending = app.thread.pendingApproval;
  if (pending) {
    const map = { y: "allow", a: "allow_always", n: "deny" };
    const decision = map[e.key.toLowerCase()];
    if (decision && (decision !== "allow_always" || pending.ev.remember_label)) { e.preventDefault(); socket.send({ type: "approval", id: pending.id, decision }); return; }
  }
  if (e.key === "?") { e.preventDefault(); app.showHelp(); return; }
  if (e.key === "/" ) { e.preventDefault(); app.composer.setValue("/"); app.composer._complete(); }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && app.state) document.title = `${app.state.busy ? "● " : ""}${app.state.session.title || "New chat"} · RBH Code`;
});

window.addEventListener("beforeunload", (e) => { if (app.state?.busy) { e.preventDefault(); e.returnValue = ""; } });

socket.connect();
app.composer.focus();
window.rbhcode = app;
