
import { h, icon, clear, fuzzy, fmtTokens, shortCount } from "./util.js";
import { api } from "./api.js";
import { openDialog, toast, shortcutsTable } from "./dialogs.js";

export const formatWindow = (n) => shortCount(n, 2, "K");

export function parseWindow(text) {
  let t = String(text).trim().toLowerCase().replace(/[,_\s]/g, "");
  let mult = 1;
  if (t.endsWith("k")) { mult = 1000; t = t.slice(0, -1); }
  else if (t.endsWith("m")) { mult = 1_000_000; t = t.slice(0, -1); }
  if (!/^\d*\.?\d+$/.test(t)) return null;
  const n = Math.round(parseFloat(t) * mult);
  return n >= 1000 ? n : null;
}

export async function contextDialog(app) {
  let info;
  try { info = await api("GET", "/api/context"); } catch (e) { toast(e.message, "error"); return; }
  const busy = () => !!app.state?.busy;
  let chosen = info.configured;

  const known = info.used != null && !!info.window;
  const pct = known ? Math.min(100, Math.round((info.used / info.window) * 100)) : 0;
  const level = pct > 90 ? "high" : pct > 70 ? "mid" : "low";
  const meter = info.used == null && !info.window ? null : h("div", { class: "ctx-meter", dataset: { level } },
    h("div", { class: "ctx-meter-top" },
      info.used != null ? h("span", { class: "ctx-meter-used", text: `${info.estimated ? "~" : ""}${fmtTokens(info.used)} used` }) : h("span"),
      info.window ? h("span", { class: "ctx-meter-of", text: known ? `of ${formatWindow(info.window)} · ${info.estimated ? "~" : ""}${pct}%` : `${formatWindow(info.window)} window` }) : null),
    known ? h("div", { class: "ctx-meter-bar" }, h("i", { style: { width: `${pct}%` } })) : null);

  const sizes = [...new Set([...info.presets, info.configured])].sort((a, b) => a - b);
  const grid = h("div", { class: "size-grid", role: "radiogroup", "aria-label": "Context window size" });
  const custom = h("input", { type: "text", class: "field", placeholder: "e.g. 48000 or 48k", "aria-label": "Custom context window size", inputmode: "numeric", autocomplete: "off" });
  const note = h("div", { class: "ctx-note", "aria-live": "polite" });
  const server = h("div", { class: "ctx-server", "aria-live": "polite" });
  const apply = h("button", { type: "button", class: "btn primary", onclick: () => save() }, "Apply");
  const compact = h("button", { type: "button", class: "btn ghost", title: "Summarize the conversation to free up context", onclick: () => doCompact() }, icon("zap", 14), "Compact now");

  const sync = () => {
    grid.querySelectorAll(".size-opt").forEach((b) => {
      const on = Number(b.dataset.size) === chosen && !custom.value.trim();
      b.classList.toggle("selected", on); b.setAttribute("aria-checked", String(on));
    });
    const typed = custom.value.trim();
    note.className = "ctx-note";
    if (typed) {
      const n = parseWindow(typed);
      if (n === null) { note.textContent = "Enter a size of at least 1000 tokens, like 48000 or 48k."; note.classList.add("bad"); }
      else { note.textContent = `${n.toLocaleString()} tokens`; chosen = n; }
    } else note.textContent = "";
    const target = typed ? parseWindow(typed) : chosen;
    const warn = busy() ? "Wait for the agent to finish before changing this." : "";
    apply.disabled = busy() || target === null || target === info.configured;
    apply.title = warn;
    compact.disabled = busy() || app.thread.isEmpty;
    server.classList.toggle("warn", !!(info.server_limit && target && target > info.server_limit));
  };

  for (const size of sizes) {
    grid.append(h("button", { type: "button", role: "radio", class: "size-opt", dataset: { size }, onclick: () => { custom.value = ""; chosen = size; sync(); } },
      h("b", { text: formatWindow(size) }), size === info.configured ? h("small", { text: "current" }) : null));
  }
  custom.addEventListener("input", sync);
  custom.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); if (!apply.disabled) save(); } });

  const showServer = (limit) => {
    clear(server);
    if (!limit) return;
    server.append(icon("server", 13), h("span", { text: `Your server reports a limit of ${formatWindow(limit)}.` + (limit < info.configured ? " That is what is used until you raise it on the server." : "") }));
    info.server_limit = limit; sync();
  };
  if (info.server_limit) showServer(info.server_limit);
  api("POST", "/api/context/probe").then((r) => { if (r.server_limit) showServer(r.server_limit); }).catch(() => {});

  const save = async () => {
    const tokens = custom.value.trim() ? parseWindow(custom.value) : chosen;
    if (!tokens) return;
    apply.disabled = true;
    try {
      const r = await api("PUT", "/api/context", { tokens });
      toast(`Context window: ${formatWindow(r.configured)} tokens${r.saved ? " (saved)" : " (this session only)"}`, "ok");
      dlg.close();
    } catch (e) { note.textContent = e.message; note.className = "ctx-note bad"; sync(); }
  };
  const doCompact = async () => {
    try { await api("POST", "/api/compact"); dlg.close(); toast("Compacting the conversation…", "info"); }
    catch (e) { toast(e.message, "warn"); }
  };

  const dlg = openDialog({
    title: "Context window", subtitle: info.provider, glyph: "sliders", width: 520, className: "ctxdlg",
    body: [meter,
      h("p", { class: "dlg-text lead", text: "How many tokens the model keeps in mind. Set it to match your server." }),
      grid, h("label", { class: "lbl", text: "Or type a size" }), custom, note, server],
    footer: [compact, h("span", { class: "grow" }), h("button", { type: "button", class: "btn ghost", onclick: () => dlg.close() }, "Cancel"), apply],
  });
  sync();
}

export async function effortDialog(app) {
  let info;
  try { info = await api("GET", "/api/effort"); } catch (e) { toast(e.message, "error"); return; }
  const levels = info.levels || [];
  const list = h("div", { class: "picker-list", role: "listbox", "aria-label": "Reasoning effort" });
  const dlg = openDialog({
    title: "Reasoning effort", subtitle: info.model, glyph: "sliders", width: 520, className: "effortdlg",
    body: [
      h("p", { class: "dlg-text lead", text: levels.length
        ? "How deeply the model reasons before it writes."
        : "This model does not expose a reasoning effort setting; the provider's own default is used." }),
      list,
    ],
  });
  const choose = async (value) => {
    try {
      const r = await api("PUT", "/api/effort", { effort: value });
      const using = r.effective && value === "auto" ? `, now using ${r.effective}` : "";
      const note = r.saved === false ? " (this session only)" : "";
      toast((value === "auto" ? `Reasoning effort: auto${using}${r.default_text ? ` (model default ${r.default_text})` : ""}` : `Reasoning effort: ${r.effective || value}`) + note, "ok");
      dlg.close();
    } catch (e) { toast(e.message, "error"); }
  };
  const item = (value, label, hint, current) => {
    const btn = h("button", { type: "button", class: "picker-item" + (current ? " current" : ""), role: "option" },
      icon(current ? "check" : "bolt", 14), h("span", { class: "pi-name", text: label }), hint ? h("span", { class: "pi-hint", text: hint }) : null);
    btn.addEventListener("click", () => choose(value));
    list.append(btn);
  };
  const requested = info.requested && info.requested !== "auto" ? (info.effective || info.requested) : "auto";
  const labels = { none: "Off", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
  item("auto", `Auto — model default${info.default_text ? ` (${info.default_text})` : ""}`,
    info.effective ? `now using ${info.effective}` : "the model decides", requested === "auto");
  for (const level of levels) {
    item(level, labels[level] || level, level, requested === level);
  }
}

export async function skillsDialog(app) {
  let data;
  try { data = await api("GET", "/api/skills"); } catch (e) { toast(e.message, "error"); return; }
  const search = h("input", { type: "text", class: "field search", placeholder: "Search skills…", "aria-label": "Search skills" });
  const list = h("div", { class: "skill-list" });
  const warnings = h("div", { class: "skill-warnings" });
  const form = h("form", { class: "skill-new", hidden: true });
  const nameIn = h("input", { type: "text", class: "field", placeholder: "skill-name", maxlength: "64", "aria-label": "Skill name", autocomplete: "off" });
  const descIn = h("input", { type: "text", class: "field", placeholder: "What it is for (optional)", "aria-label": "Skill description", autocomplete: "off" });
  const formErr = h("div", { class: "form-error", hidden: true });
  form.append(h("div", { class: "skill-new-row" }, nameIn, descIn, h("button", { type: "submit", class: "btn primary" }, "Create")), formErr,
    h("p", { class: "hint", text: "Creates .rbhcode/skills/<name>/SKILL.md in this project. Edit it, then run it with /<name>." }));

  const render = () => {
    clear(list); clear(warnings);
    const sub = dlg?.el.querySelector(".dlg-sub");
    if (sub) sub.textContent = data.enabled ? `${data.skills.length} available` : "off";
    for (const w of data.warnings || []) warnings.append(h("div", { class: "banner warn inline" }, icon("alert", 14), h("span", { text: w })));
    if (!data.enabled) { list.append(h("div", { class: "empty big" }, icon("ban", 26), h("p", { text: "Skills are turned off (skills = false in the config, or --no-skills)." }))); return; }
    const q = search.value.trim();
    const rows = data.skills.map((s) => ({ s, sc: fuzzy(q, `${s.name} ${s.description}`) })).filter((x) => x.sc !== null).sort((a, b) => b.sc - a.sc).map((x) => x.s);
    if (!rows.length) {
      list.append(h("div", { class: "empty big" }, icon("sparkle", 26),
        h("p", { text: data.skills.length ? "No skills match." : "No skills yet." }),
        data.skills.length ? null : h("p", { class: "hint", text: "A skill is a reusable set of instructions. Create one to teach the agent a routine." })));
      return;
    }
    for (const s of rows) {
      list.append(h("div", { class: "skill" },
        h("div", { class: "skill-main" },
          h("div", { class: "skill-title" }, h("code", { text: `/${s.name}` }), s.hint ? h("span", { class: "skill-hint", text: s.hint }) : null,
            h("span", { class: "badge " + (s.source === "project" ? "accent" : ""), text: s.source })),
          h("p", { class: "skill-desc", text: s.description || "No description." }),
          h("span", { class: "skill-path", title: s.path, text: s.path })),
        s.runnable ? h("button", { type: "button", class: "btn sm", title: "Put this command in the message box", onclick: () => { dlg.close(); setTimeout(() => app.composer.setValue(`/${s.name} `), 130); } }, icon("terminal", 13), "Use") : h("span", { class: "badge", text: "agent only" })));
    }
  };
  const reload = async () => {
    try { data = await api("POST", "/api/skills/reload"); render(); app.reloadCommands?.(); toast(`Reloaded: ${data.skills.length} skill${data.skills.length === 1 ? "" : "s"}`, "ok"); }
    catch (e) { toast(e.message, "error"); }
  };
  form.addEventListener("submit", async (e) => {
    e.preventDefault(); formErr.hidden = true;
    try {
      data = await api("POST", "/api/skills", { name: nameIn.value, description: descIn.value });
      nameIn.value = descIn.value = ""; form.hidden = true; render(); app.reloadCommands?.();
      toast(`Created ${data.created}`, "ok");
    } catch (err) { formErr.textContent = err.message; formErr.hidden = false; }
  });
  search.addEventListener("input", render);
  let dlg = null;
  dlg = openDialog({
    title: "Skills", subtitle: data.enabled ? `${data.skills.length} available` : "off", glyph: "sparkle", width: 680, className: "skills",
    body: [search, warnings, form, list],
    footer: [h("button", { type: "button", class: "btn ghost", onclick: reload }, icon("refresh", 14), "Reload"), h("span", { class: "grow" }),
      data.enabled ? h("button", { type: "button", class: "btn primary", onclick: () => { form.hidden = !form.hidden; if (!form.hidden) nameIn.focus(); } }, icon("plus", 14), "New skill") : null],
  });
  render();
}

const MCP_STATUS = { ready: "Connected", starting: "Connecting…", failed: "Failed", disabled: "Turned off",
  stopped: "Stopped", "not started": "Not started" };

export async function mcpDialog(app) {
  let data;
  try { data = await api("GET", "/api/mcp"); } catch (e) { toast(e.message, "error"); return; }
  const list = h("div", { class: "mcp-list" });
  const opened = new Set();
  const busy = () => !!app.state?.busy;
  let shown = "";
  const reconnectAll = h("button", { type: "button", class: "btn ghost", onclick: () => reconnect(null) }, icon("refresh", 14), "Reconnect all");

  const reconnect = async (name) => {
    try {
      data = await api("POST", "/api/mcp/reconnect", name ? { name } : {});
      render(true);
      toast(name ? `Reconnecting ${name}…` : "Reconnecting every server…", "info");
    } catch (e) { toast(e.message, e.status === 409 ? "warn" : "error"); }
  };

  const section = (server, key, title, items, row) => {
    const id = `${server}:${key}`;
    const det = h("details", { class: "mcp-section", open: opened.has(id) || null },
      h("summary", {}, icon("right", 13, "mcp-chev"), h("span", { text: title }), h("span", { class: "badge", text: items.length })),
      h("div", { class: "mcp-rows" }, items.map(row)));
    det.addEventListener("toggle", () => { if (det.open) opened.add(id); else opened.delete(id); });
    return det;
  };

  const card = (s) => {
    const ready = s.status === "ready";
    const counts = ready ? [`${s.tools.length} tool${s.tools.length === 1 ? "" : "s"}`,
      s.resources ? `${s.resources} resource${s.resources === 1 ? "" : "s"}` : null,
      s.prompts.length ? `${s.prompts.length} prompt${s.prompts.length === 1 ? "" : "s"}` : null].filter(Boolean) : [];
    const meta = [s.server?.name ? `${s.server.name}${s.server.version ? ` ${s.server.version}` : ""}` : null,
      s.protocol ? `MCP ${s.protocol}` : null, ...counts].filter(Boolean).join(" · ");
    const canReconnect = data.started && s.enabled && s.status !== "starting";
    const why = !data.started ? "MCP servers were not started for this session" : !s.enabled ? "Turned off in the config (enabled = false)"
      : s.status === "starting" ? "Already connecting" : busy() ? "Wait for the agent to finish first" : `Restart ${s.name}`;
    return h("div", { class: "mcp-card", dataset: { status: s.status } },
      h("div", { class: "mcp-head" },
        h("span", { class: "mcp-dot", "aria-hidden": "true" }),
        h("strong", { class: "mcp-name", text: s.name }),
        h("span", { class: "badge", text: s.transport }),
        h("span", { class: "mcp-status", text: MCP_STATUS[s.status] || s.status }),
        h("span", { class: "grow" }),
        h("button", { type: "button", class: "btn ghost sm", title: why, disabled: !canReconnect || busy() || null,
          onclick: () => reconnect(s.name) }, icon("refresh", 13), "Reconnect")),
      h("div", { class: "mcp-target", title: s.target, text: s.target }),
      meta ? h("div", { class: "mcp-meta", text: meta }) : null,
      s.error ? h("div", { class: "mcp-error", role: "alert" }, icon("alert", 14), h("span", { text: s.error })) : null,
      ready && s.tools.length ? section(s.name, "tools", "Tools", s.tools, (t) => h("div", { class: "mcp-row" },
        h("div", { class: "mcp-row-top" }, h("code", { text: t.name, title: `The model calls it as ${t.id}` }),
          t.read_only ? h("span", { class: "badge", title: "The server says this tool only reads", text: "read-only" }) : null,
          t.auto_approved ? h("span", { class: "badge ok", title: "Listed in auto_approve: runs without asking", text: "auto-approved" }) : null),
        t.description ? h("p", { class: "mcp-desc", text: t.description }) : null)) : null,
      ready && !s.tools.length ? h("div", { class: "mcp-meta", text: "This server offers no tools." }) : null,
      ready && s.prompts.length ? section(s.name, "prompts", "Prompts", s.prompts, (p) => h("div", { class: "mcp-row" },
        h("div", { class: "mcp-row-top" }, h("code", { text: `/mcp prompt ${s.name} ${p.name}${p.arguments.map((a) => ` ${a}=…`).join("")}` })),
        p.description ? h("p", { class: "mcp-desc", text: p.description }) : null)) : null);
  };

  const render = (force = false) => {
    const key = JSON.stringify([data, busy()]);
    if (!force && key === shown) return;
    shown = key;
    clear(list);
    if (!data.servers.length) {
      list.append(h("div", { class: "empty big" }, icon("plug", 26),
        h("p", { text: "No MCP servers are configured." }),
        h("p", { class: "hint" }, "Add one to ", h("code", { text: data.config_file }), ", for example:"),
        h("pre", { class: "mcp-sample", text: '[mcp_servers.files]\ncommand = "npx"\nargs = ["-y", "@modelcontextprotocol/server-filesystem", "."]' })));
    } else {
      if (!data.started) list.append(h("div", { class: "banner warn inline" }, icon("alert", 14), h("span", { text: "MCP servers were not started for this session (RBH Code was run with --no-mcp)." })));
      list.append(...data.servers.map(card));
    }
    const sub = dlg?.el.querySelector(".dlg-sub");
    if (sub) sub.textContent = summary();
    reconnectAll.hidden = !data.started || !data.servers.some((s) => s.enabled);
    reconnectAll.disabled = busy();
  };
  const summary = () => {
    const n = data.servers.length, ready = data.servers.filter((s) => s.status === "ready").length;
    return n ? `${ready} of ${n} connected` : "none configured";
  };

  let dlg = null;
  const timer = setInterval(async () => {
    try { data = await api("GET", "/api/mcp"); render(); } catch {}
  }, 1500);
  dlg = openDialog({
    title: "MCP servers", subtitle: summary(), glyph: "plug", width: 720, className: "mcp", body: list,
    footer: [reconnectAll, h("span", { class: "grow" }), h("span", { class: "hint mcp-foot", text: "Servers are set up in your user config. /mcp works in the message box too." })],
    onClose: () => clearInterval(timer),
  });
  render(true);
}

const PERM_LABEL = { read: "Read-only", write: "Edits files", exec: "Runs commands", network: "Network" };

export async function toolsDialog() {
  let data;
  try { data = await api("GET", "/api/tools"); } catch (e) { toast(e.message, "error"); return; }
  const search = h("input", { type: "text", class: "field search", placeholder: "Search tools…", "aria-label": "Search tools" });
  const list = h("div", { class: "tool-list" });
  const render = () => {
    clear(list);
    const q = search.value.trim();
    const rows = data.tools.filter((t) => fuzzy(q, `${t.name} ${t.label} ${t.description}`) !== null);
    if (!rows.length) { list.append(h("div", { class: "empty", text: "No tools match." })); return; }
    const groups = new Map();
    for (const t of rows) { const k = t.permission || "other"; groups.set(k, [...(groups.get(k) || []), t]); }
    for (const [perm, tools] of groups) {
      list.append(h("div", { class: "picker-group" }, h("span", { text: PERM_LABEL[perm] || perm }), h("span", { class: "badge", text: tools.length })));
      for (const t of tools) list.append(h("div", { class: "tool-row" }, h("code", { text: t.name }), h("span", { class: "tool-row-desc", text: t.description || t.label })));
    }
  };
  search.addEventListener("input", render);
  openDialog({ title: "Tools", subtitle: `${data.tools.length} available to the agent`, glyph: "terminal", width: 640, className: "picker", body: [search, list] });
  render();
}

export function helpDialog(app) {
  const body = h("div", { class: "help" });
  const tabs = h("div", { class: "tabs", role: "tablist" });
  const panel = h("div", { class: "tab-panel" });
  const search = h("input", { type: "text", class: "field search", placeholder: "Search commands…", "aria-label": "Search commands" });
  const show = (which) => {
    tabs.querySelectorAll("button").forEach((b) => { const on = b.dataset.tab === which; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
    clear(panel);
    if (which === "shortcuts") { panel.append(shortcutsTable()); return; }
    panel.append(search);
    const list = h("div", { class: "picker-list" });
    panel.append(list);
    const render = () => {
      clear(list);
      const q = search.value.trim();
      const rows = (app.commands || []).filter((c) => !c.skill).map((c) => ({ c, sc: fuzzy(q, `${c.name} ${c.description}`) })).filter((x) => x.sc !== null).sort((a, b) => b.sc - a.sc);
      for (const { c } of rows) {
        list.append(h("button", { type: "button", class: "picker-item", onclick: () => { dlg.close(); setTimeout(() => app.runCommand(c), 130); } },
          icon("terminal", 14), h("span", { class: "pi-name", text: `/${c.name}` }), c.args ? h("span", { class: "pi-args", text: c.args }) : null, h("span", { class: "pi-hint", text: c.description })));
      }
      list.append(h("p", { class: "hint", text: "Type @ in the message box to point at a file. Skills run as /<skill-name>." }));
    };
    search.addEventListener("input", render);
    render();
    search.focus();
  };
  for (const [id, label] of [["commands", "Commands"], ["shortcuts", "Shortcuts"]]) {
    tabs.append(h("button", { type: "button", role: "tab", class: "tab", dataset: { tab: id }, onclick: () => show(id) }, label));
  }
  body.append(tabs, panel);
  const dlg = openDialog({ title: "Help", subtitle: "commands and keys", glyph: "keyboard", width: 640, className: "picker", body });
  show("commands");
}

export function modeMenu(anchor, app) {
  document.querySelector(".popover")?.remove();
  const s = app.state;
  if (!s) return;
  const pop = h("div", { class: "popover", role: "menu", "aria-label": "Permission mode" },
    h("div", { class: "popover-title", text: "Permission mode" }),
    s.modes.map((m) => h("button", { type: "button", role: "menuitemradio", "aria-checked": String(m.name === s.mode), class: "popover-item" + (m.name === s.mode ? " current" : ""), dataset: { mode: m.name },
      onclick: () => { close(); app.setMode(m.name); } },
    h("span", { class: "pop-text", style: m.color ? `--mode-color:${m.color}` : "" }, h("b", { text: m.name }), h("small", { text: m.help })), m.name === s.mode ? icon("check", 14) : null)),
    h("div", { class: "popover-foot", text: "Shift+Tab cycles modes" }));
  const close = () => { pop.remove(); document.removeEventListener("mousedown", away, true); document.removeEventListener("keydown", key, true); anchor.focus?.(); };
  const away = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) close(); };
  const key = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
  document.addEventListener("mousedown", away, true);
  document.addEventListener("keydown", key, true);
  anchor.parentElement.append(pop);
  const r = anchor.getBoundingClientRect(), host = anchor.parentElement.getBoundingClientRect();
  pop.style.left = `${Math.max(0, Math.min(r.left - host.left, host.width - pop.offsetWidth))}px`;
  pop.querySelector(".current, .popover-item")?.focus();
  pop.addEventListener("keydown", (e) => {
    const items = [...pop.querySelectorAll(".popover-item")], i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  });
}

export function attachmentViewer(att) {
  const body = att.preview || att.url
    ? h("div", { class: "viewer" }, h("img", { src: att.preview || att.url, alt: att.name }))
    : h("div", { class: "empty big" }, icon("file", 28), h("p", { text: att.describe || "No preview for this file type." }));
  openDialog({ title: att.name, subtitle: att.describe || "", glyph: "image", width: 900, className: "viewer-dlg", body });
}
