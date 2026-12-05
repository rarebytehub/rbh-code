
import { h, icon, clear, fuzzy, MOD, $ } from "./util.js";
import { api } from "./api.js";
import { renderDiff, diffStat, splitDiff } from "./thread.js";

const stack = [];

export function openDialog({ title, subtitle = "", glyph = "sparkle", width = 560, body, footer = null, className = "", onClose }) {
  const layer = $("#layer");
  const previous = document.activeElement;
  let closed = false;
  const close = (result) => {
    if (closed) return;
    closed = true;
    const i = stack.indexOf(api_);
    if (i >= 0) stack.splice(i, 1);
    overlay.classList.add("leaving");
    setTimeout(() => overlay.remove(), 120);
    previous?.focus?.();
    onClose?.(result);
  };
  const closeBtn = h("button", { type: "button", class: "dlg-close", "aria-label": "Close", title: "Close (Esc)", onclick: () => close() }, icon("x", 16));
  const bodyEl = h("div", { class: "dlg-body" }, body);
  const footEl = footer ? h("div", { class: "dlg-foot" }, footer) : null;
  const dlg = h("div", { class: `dialog ${className}`, role: "dialog", "aria-modal": "true", "aria-label": title, style: { maxWidth: `${width}px` }, tabindex: "-1" },
    h("header", { class: "dlg-head" },
      h("h2", { class: "dlg-title", text: title }), subtitle ? h("span", { class: "dlg-sub", text: subtitle }) : null, closeBtn),
    bodyEl, footEl);
  const overlay = h("div", { class: "overlay", onmousedown: (e) => { if (e.target === overlay) close(); } }, dlg);
  layer.append(overlay);
  const api_ = { el: dlg, body: bodyEl, close, overlay };
  stack.push(api_);
  requestAnimationFrame(() => {
    const first = dlg.querySelector("[autofocus], input:not([type=checkbox]), textarea, select");
    (first || dlg).focus();
  });
  return api_;
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && stack.length) { e.preventDefault(); e.stopPropagation(); stack[stack.length - 1].close(); }
}, true);

export const dialogOpen = () => stack.length > 0;

export function toast(message, kind = "info", ms = 3800) {
  let host = $("#toasts");
  if (!host) { host = h("div", { id: "toasts", class: "toasts", "aria-live": "polite" }); $("#layer").append(host); }
  const el = h("div", { class: `toast ${kind}`, role: "status" }, icon(kind === "error" ? "ban" : kind === "warn" ? "alert" : kind === "ok" ? "check" : "sparkle", 15), h("span", { text: message }));
  host.append(el);
  setTimeout(() => { el.classList.add("leaving"); setTimeout(() => el.remove(), 200); }, ms);
}

export function confirmDialog({ title, message, confirm = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    let answer = false;
    const yes = h("button", { type: "button", class: `btn ${danger ? "danger-solid" : "primary"}`, onclick: () => { answer = true; dlg.close(); } }, confirm);
    const no = h("button", { type: "button", class: "btn ghost", onclick: () => dlg.close() }, "Cancel");
    const dlg = openDialog({ title, glyph: danger ? "alert" : "sparkle", width: 440, className: "small",
      body: h("p", { class: "dlg-text", text: message }), footer: [no, yes], onClose: () => resolve(answer) });
    requestAnimationFrame(() => yes.focus());
  });
}

export function promptDialog({ title, label, value = "", confirm = "Save" }) {
  return new Promise((resolve) => {
    let answer = null;
    const input = h("input", { type: "text", class: "field", value, maxlength: "120", "aria-label": label });
    const submit = () => { if (input.value.trim()) { answer = input.value.trim(); dlg.close(); } };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } });
    const dlg = openDialog({ title, glyph: "pencil", width: 440, className: "small",
      body: [h("label", { class: "lbl", text: label }), input],
      footer: [h("button", { type: "button", class: "btn ghost", onclick: () => dlg.close() }, "Cancel"),
        h("button", { type: "button", class: "btn primary", onclick: submit }, confirm)],
      onClose: () => resolve(answer) });
    requestAnimationFrame(() => { input.focus(); input.select(); });
  });
}

export async function modelPicker(app) {
  let data;
  try { data = await api("GET", "/api/models"); } catch (e) { toast(e.message, "error"); return; }
  const input = h("input", { type: "text", class: "field search", placeholder: "Search models, or type a model name…", "aria-label": "Search models" });
  const list = h("div", { class: "picker-list", role: "listbox" });
  const err = h("div", { class: "form-error", hidden: true });
  let flat = [], index = 0;

  const choose = async (model) => {
    err.hidden = true;
    try {
      await api("POST", "/api/model", { model, save: true });
      toast(`Switched to ${model}`, "ok");
      dlg.close();
    } catch (e) { err.textContent = e.message; err.hidden = false; }
  };

  const effortHint = (g, m) => {
    const info = g.info?.[m] || {};
    const levels = info.levels || [];
    if (!levels.length) return "no reasoning effort setting";
    const def = info.default_text ? ` · default ${info.default_text}` : "";
    const using = info.effective ? ` · using ${info.effective}` : "";
    return `effort: ${levels.join(" · ")}${def}${using}`;
  };
  const render = () => {
    clear(list); flat = [];
    const q = input.value.trim();
    const currentProvider = data.current.split("/")[0];
    for (const g of data.groups) {
      const rows = g.models.map((m) => ({ m, s: fuzzy(q, m) })).filter((x) => x.s !== null).sort((a, b) => b.s - a.s).map((x) => x.m);
      if (!rows.length) continue;
      list.append(h("div", { class: "picker-group" }, h("span", { text: g.provider }), h("span", { class: "badge " + (g.ready ? "ok" : "warn"), text: g.ready ? g.type : g.auth })));
      for (const m of rows) { flat.push({ model: m, ready: g.ready }); list.append(row(m, g.ready, false, effortHint(g, m))); }
    }
    if (q) {
      const custom = q.includes("/") ? q : `${currentProvider}/${q}`;
      if (!flat.some((f) => f.model === custom)) {
        flat.push({ model: custom, custom: true, ready: true });
        list.append(h("div", { class: "picker-group" }, h("span", { text: "Use a model name" })), row(custom, true, true));
      }
    }
    if (!flat.length) list.append(h("div", { class: "empty", text: "No models match. Add a provider to get more." }));
    index = Math.min(index, Math.max(0, flat.length - 1));
    mark();
  };
  const row = (m, ready, custom = false, hint = "") => {
    const i = flat.length - 1;
    return h("button", { type: "button", class: "picker-item" + (m === data.current ? " current" : ""), role: "option", dataset: { i },
      onclick: () => choose(m), onmousemove: () => { index = i; mark(); } },
    icon(custom ? "plus" : "bolt", 14), h("span", { class: "pi-name", text: m }),
    hint ? h("span", { class: "pi-hint", text: hint }) : null,
    m === data.current ? icon("check", 14, "pi-check") : null);
  };
  const mark = () => {
    list.querySelectorAll(".picker-item").forEach((el) => el.classList.toggle("active", Number(el.dataset.i) === index));
    list.querySelector(".picker-item.active")?.scrollIntoView({ block: "nearest" });
  };
  input.addEventListener("input", () => { index = 0; render(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); index = Math.min(flat.length - 1, index + 1); mark(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); index = Math.max(0, index - 1); mark(); }
    else if (e.key === "Enter" && flat[index]) { e.preventDefault(); choose(flat[index].model); }
  });
  const dlg = openDialog({
    title: "Switch model", subtitle: data.current, glyph: "bolt", width: 560, className: "picker",
    body: [input, err, list],
    footer: [
      h("span", { class: "grow" }),
      h("button", { type: "button", class: "btn ghost", onclick: () => { dlg.close(); setTimeout(() => app.showEffort?.(), 130); } }, icon("sliders", 14), "Reasoning effort"),
      h("button", { type: "button", class: "btn ghost", onclick: () => { dlg.close(); providersDialog(app, { add: true }); } }, icon("plus", 14), "Add provider"),
    ],
  });
  render();
}

export async function providersDialog(app, { add = false } = {}) {
  let data;
  try { data = await api("GET", "/api/providers"); } catch (e) { toast(e.message, "error"); return; }
  const body = h("div", { class: "prov" });
  const dlg = openDialog({ title: "Providers", subtitle: "Where your models come from", glyph: "server", width: 720, className: "providers", body });

  const reload = async () => { data = await api("GET", "/api/providers"); showList(); };

  const showList = () => {
    clear(body);
    dlg.el.querySelector(".dlg-title").textContent = "Providers";
    body.append(h("div", { class: "prov-top" },
      h("p", { class: "dlg-text", text: "Connect a local server (Ollama, LM Studio…) or a hosted API. Keys are stored on this machine only." }),
      h("button", { type: "button", class: "btn primary", onclick: showPresets }, icon("plus", 14), "Add provider")));
    for (const p of data.providers) {
      body.append(h("div", { class: "prov-card" + (p.current ? " current" : "") },
        h("div", { class: "pc-main" },
          h("div", { class: "pc-title" }, h("strong", { text: p.name }),
            h("span", { class: "badge", text: p.type }),
            h("span", { class: "badge " + (p.requires_key && !p.has_key ? "warn" : "ok"), text: p.auth }),
            p.current ? h("span", { class: "badge accent", text: "in use" }) : null),
          h("div", { class: "pc-url", text: p.base_url }),
          h("div", { class: "pc-meta", text: `${p.default_model || "no default model"}${p.models.length ? ` · +${p.models.length} models` : ""}${p.reasoning_effort ? ` · effort ${p.reasoning_effort}` : ""} · ${p.origin}` })),
        h("div", { class: "pc-actions" },
          h("button", { type: "button", class: "btn ghost sm", onclick: () => showForm(p) }, icon("pencil", 13), "Edit"),
          p.removable ? h("button", { type: "button", class: "btn ghost sm danger", onclick: () => remove(p) }, icon("trash", 13), p.builtin ? "Reset" : "Remove") : null)));
    }
  };

  const remove = async (p) => {
    if (!(await confirmDialog({ title: p.builtin ? `Reset ${p.name}?` : `Remove ${p.name}?`, danger: true, confirm: p.builtin ? "Reset" : "Remove",
      message: p.builtin ? "Your changes to this built-in provider will be discarded." : "The provider and its stored key will be deleted from this machine." }))) return;
    try { await api("DELETE", `/api/providers/${encodeURIComponent(p.name)}`); toast(`${p.name} ${p.builtin ? "reset" : "removed"}`, "ok"); await reload(); }
    catch (e) { toast(e.message, "error"); }
  };

  const showPresets = () => {
    clear(body);
    dlg.el.querySelector(".dlg-title").textContent = "Add provider";
    body.append(h("button", { type: "button", class: "btn ghost sm back", onclick: showList }, icon("right", 13, "flip"), "Back"),
      h("div", { class: "preset-grid" }, data.presets.map((pr) =>
        h("button", { type: "button", class: "preset", onclick: () => showForm(null, pr) },
          h("strong", { text: pr.label }), h("span", { text: pr.blurb }),
          h("em", { text: pr.local ? "Runs on your machine" : pr.key_env ? `Needs ${pr.key_env}` : "Any URL" })))));
  };

  const showForm = (existing, preset) => {
    clear(body);
    const editing = !!existing;
    dlg.el.querySelector(".dlg-title").textContent = editing ? `Edit ${existing.name}` : `Add ${preset.label}`;
    const taken = new Set(data.providers.map((p) => p.name));
    let suggested = preset?.name || "provider";
    if (!editing) { let n = 2; const base = suggested; while (taken.has(suggested)) suggested = `${base}-${n++}`; }
    const v = existing || { name: suggested, type: preset.type, base_url: preset.base_url, api_key_env: preset.key_env || "", default_model: "", models: [], context_window: null, key_stored: false, reasoning_effort: "", effort_levels: [], effort_default_note: "" };
    const f = {
      name: h("input", { class: "field", value: v.name, readonly: editing, maxlength: "40", spellcheck: "false" }),
      type: h("select", { class: "field" }, ["openai", "anthropic", "gemini"].map((t) => h("option", { value: t, selected: t === v.type, text: { openai: "OpenAI-compatible", anthropic: "Anthropic Messages API", gemini: "Google Gemini API" }[t] }))),
      base_url: h("input", { class: "field", value: v.base_url, placeholder: "https://api.example.com/v1", spellcheck: "false" }),
      api_key: h("input", { class: "field", type: "password", autocomplete: "off", placeholder: v.key_stored ? "Stored key kept — type to replace" : "Paste the API key (optional for local servers)" }),
      api_key_env: h("input", { class: "field", value: v.api_key_env || "", placeholder: "Or an environment variable name, e.g. OPENAI_API_KEY", spellcheck: "false" }),
      default_model: h("input", { class: "field", value: v.default_model || "", placeholder: "Default model name", spellcheck: "false", list: "model-suggest" }),
      models: h("textarea", { class: "field", rows: "3", placeholder: "One model name per line (Detect fills this in)", spellcheck: "false" }),
      context_window: h("input", { class: "field", type: "number", min: "1", value: v.context_window || "", placeholder: "Optional, in tokens" }),
      effort: h("select", { class: "field" }),
    };
    const effortHint = h("small", { text: "" });
    f.models.value = (v.models || []).join("\n");
    const label = (level) => ({ none: "Off", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" }[level] || level);
    const fillEffort = (info, keep = null) => {
      const levels = info.levels || [];
      const fallback = info.default_text || info.default || "";
      f.effort.dataset.supported = levels.length ? "1" : "0";
      const explicitAuto = (v.reasoning_effort || "").toLowerCase() === "auto";
      clear(f.effort);
      f.effort.append(h("option", { value: explicitAuto ? "auto" : "", text: levels.length ? `Auto — model default${fallback ? ` (${fallback})` : ""}` : "No effort setting for this model" }));
      levels.forEach((level) => f.effort.append(h("option", { value: level, text: `${label(level)} (${level})` })));
      const saved = (v.reasoning_effort || "").toLowerCase();
      if (keep && levels.includes(keep)) f.effort.value = keep;
      else if (saved && saved !== "auto" && levels.includes(saved)) f.effort.value = saved;
      effortHint.textContent = levels.length
        ? `Default: ${fallback || "model default"}.`
        : saved && saved !== "auto"
          ? `This model does not expose a reasoning effort setting; the saved '${saved}' is kept for models that do.`
          : "This model does not expose a reasoning effort setting.";
    };
    let effortSeq = 0;
    const refreshEffort = async () => {
      const keep = f.effort.value;
      const seq = ++effortSeq;
      const q = new URLSearchParams({ type: f.type.value, model: f.default_model.value.trim(), provider: f.name.value.trim(), base_url: f.base_url.value.trim() });
      try {
        const info = await api("GET", `/api/reasoning?${q}`);
        if (seq === effortSeq) fillEffort(info, keep);
      } catch {
        if (seq === effortSeq) fillEffort({ levels: [] }, keep);
      }
    };
    fillEffort({ levels: v.effort_levels || [], default_text: v.effort_default_note || v.effort_default || "" });
    refreshEffort();
    const datalist = h("datalist", { id: "model-suggest" });
    const status = h("div", { class: "status", hidden: true });
    const say = (text, kind) => { status.textContent = text; status.className = `status ${kind}`; status.hidden = !text; };
    const field = (label, el, hint) => h("div", { class: "frow" }, h("label", { class: "lbl", text: label }), el, hint ? (typeof hint === "string" ? h("small", { text: hint }) : hint) : null);
    const payload = () => ({
      name: f.name.value.trim(), type: f.type.value, base_url: f.base_url.value.trim(), api_key: f.api_key.value,
      api_key_env: f.api_key_env.value.trim(), default_model: f.default_model.value.trim(),
      models: f.models.value.split("\n").map((s) => s.trim()).filter(Boolean),
      context_window: f.context_window.value || null,
      ...(f.effort.dataset.supported === "1" ? { reasoning_effort: f.effort.value || "" } : {}),
    });
    const detect = async (btn) => {
      btn.disabled = true; say("Asking the server which models it offers…", "info");
      try {
        const r = await api("POST", "/api/providers/detect", payload());
        clear(datalist); r.models.forEach((m) => datalist.append(h("option", { value: m })));
        if (r.models.length) {
          const existingList = f.models.value.split("\n").map((s) => s.trim()).filter(Boolean);
          f.models.value = [...new Set([...existingList, ...r.models])].join("\n");
          if (!f.default_model.value) f.default_model.value = r.models[0];
          refreshEffort();
        }
        say(r.models.length ? `Found ${r.models.length} model${r.models.length === 1 ? "" : "s"}.` : "The server connected but reported no models.", r.models.length ? "ok" : "warn");
      } catch (e) { say(e.message, "error"); }
      btn.disabled = false;
    };
    const test = async (btn) => {
      const p = payload();
      if (!p.default_model) { say("Enter a default model to test with.", "warn"); return; }
      btn.disabled = true; say("Sending a tiny test request…", "info");
      try {
        const r = await api("POST", "/api/providers/test", { ...p, model: p.default_model });
        say(`${r.ok ? "Connected" : "Failed"} in ${r.seconds}s: ${r.message}`, r.ok ? "ok" : "error");
      } catch (e) { say(e.message, "error"); }
      btn.disabled = false;
    };
    const saveBtn = h("button", { type: "button", class: "btn primary", onclick: async () => {
      saveBtn.disabled = true;
      try {
        const p = payload();
        await api("PUT", `/api/providers/${encodeURIComponent(p.name)}`, p);
        toast(`${p.name} saved`, "ok");
        await reload();
        if (!editing && p.default_model && await confirmDialog({ title: `Use ${p.name}/${p.default_model}?`, message: "Switch to this model now?", confirm: "Switch" })) {
          try { await api("POST", "/api/model", { model: `${p.name}/${p.default_model}` }); toast("Model switched", "ok"); dlg.close(); } catch (e) { toast(e.message, "error"); }
        }
      } catch (e) { say(e.message, "error"); }
      saveBtn.disabled = false;
    } }, "Save provider");
    const detectBtn = h("button", { type: "button", class: "btn ghost", onclick: () => detect(detectBtn) }, icon("refresh", 14), "Detect models");
    const testBtn = h("button", { type: "button", class: "btn ghost", onclick: () => test(testBtn) }, icon("zap", 14), "Test");
    body.append(
      h("button", { type: "button", class: "btn ghost sm back", onclick: editing ? showList : showPresets }, icon("right", 13, "flip"), "Back"),
      h("div", { class: "form" },
        field("Name", f.name, editing ? null : "Used as provider/model, e.g. " + (f.name.value || "name") + "/qwen3.8:27b"),
        field("API format", f.type),
        field("Server URL", f.base_url),
        field("API key", f.api_key, v.key_stored ? "A key is stored. Leave blank to keep it." : null),
        field("Key from environment", f.api_key_env),
        field("Default model", f.default_model),
        field("More models", f.models),
        field("Context window", f.context_window),
        field("Reasoning effort", f.effort, effortHint),
        datalist, status,
        h("div", { class: "form-actions" }, detectBtn, testBtn, h("span", { class: "grow" }), saveBtn)));
    f.base_url.focus();
    f.default_model.addEventListener("input", refreshEffort);
    f.type.addEventListener("change", refreshEffort);
    f.base_url.addEventListener("change", refreshEffort);
    f.name.addEventListener("change", refreshEffort);
  };

  if (add) showPresets(); else showList();
}

const hunks = (lines) => { const i = lines.findIndex((l) => l.startsWith("@@")); return i >= 0 ? lines.slice(i) : lines; };
const STATUS_LABEL = { added: "new", deleted: "deleted", renamed: "renamed" };

function fileHeading(f) {
  const i = f.name.lastIndexOf("/");
  const dir = i >= 0 ? f.name.slice(0, i + 1) : "";
  const base = i >= 0 ? f.name.slice(i + 1) : f.name;
  return h("span", { class: "dfile-name", title: f.from ? `${f.from} → ${f.name}` : f.name },
    dir ? h("span", { class: "dfile-dir", text: dir }) : null, h("span", { class: "dfile-base", text: base }));
}

export async function diffDialog() {
  let data;
  try { data = await api("GET", "/api/diff"); } catch (e) { toast(e.message, "error"); return; }
  const files = splitDiff(data.diff);
  const body = h("div", { class: "diffview" });
  if (!files.length) {
    body.append(h("div", { class: "empty big" }, icon("check", 28), h("p", { text: data.source === "git" ? "No uncommitted changes to tracked files." : "No files have been changed in this session." })));
  } else {
    const total = diffStat(data.diff);
    const sections = [];
    const toggle = h("button", { type: "button", class: "btn quiet sm", text: files.length > 6 ? "Expand all" : "Collapse all" });
    toggle.addEventListener("click", () => {
      const open = sections.some((d) => !d.open);
      sections.forEach((d) => { d.open = open; });
      toggle.textContent = open ? "Collapse all" : "Expand all";
    });
    body.append(h("div", { class: "diff-summary" },
      h("span", { class: "diff-count", text: `${files.length} file${files.length === 1 ? "" : "s"} changed` }),
      h("span", { class: "plus", text: `+${total.add}` }), h("span", { class: "minus", text: `−${total.del}` }),
      h("span", { class: "grow" }),
      files.length > 1 ? toggle : null));
    for (const f of files) {
      const s = diffStat(f.lines.join("\n"));
      const sec = h("details", { class: "dfile", open: files.length <= 6 },
        h("summary", {}, icon("right", 13, "dfile-chev"), icon("file", 14), fileHeading(f),
          STATUS_LABEL[f.status] ? h("span", { class: `badge dstatus ${f.status}`, text: STATUS_LABEL[f.status] }) : null,
          f.binary ? h("span", { class: "badge", text: "binary" }) : h("span", { class: "dfile-stat" }, h("span", { class: "plus", text: `+${s.add}` }), h("span", { class: "minus", text: `−${s.del}` }))),
        f.binary ? h("div", { class: "empty small", text: "Binary file changed." }) : renderDiff(hunks(f.lines).join("\n"), 400));
      sections.push(sec);
      body.append(sec);
    }
  }
  openDialog({ title: "Changes", subtitle: data.source === "git" ? "Uncommitted" : "Edited in this session", glyph: "diff", width: 980, className: "wide", body });
}

export function shortcutsTable() {
  const rows = [
    ["Enter", "Send the message"], ["Shift+Enter", "New line"], ["@", "Mention a file"], ["/", "Commands and skills"],
    ["Shift+Tab", "Cycle the permission mode"], ["↑ in an empty box", "Recall a previous message"],
    ["Esc", "Stop the running turn"], [`${MOD}+K`, "Command palette"], [`${MOD}+/`, "Switch model"],
    [`${MOD}+.`, "Context window"], ["Alt+T", "Expand or collapse all tool output"],
    [`${MOD}+B`, "Show or hide the sidebar"], [`${MOD}+Shift+O`, "New chat"],
    ["Y / A / N", "Allow / always allow / deny a permission request"], ["?", "Help"],
  ];
  return h("table", { class: "keys" }, h("tbody", {}, rows.map(([k, d]) => h("tr", {}, h("td", {}, k.split("+").map((p, i) => [i ? "+" : null, h("kbd", { text: p })])), h("td", { text: d })))));
}

export function paletteDialog(app) {
  const s = app.state;
  const send = (text) => () => app.composer.setValue(text, { send: true });
  const fill = (text) => () => app.composer.setValue(text);
  const base = [
    { label: "New chat", hint: `${MOD}+Shift+O`, glyph: "plus", run: () => app.newChat() },
    { label: "Switch model…", hint: `${MOD}+/`, glyph: "bolt", run: () => modelPicker(app) },
    { label: "Context window…", hint: `${MOD}+.`, glyph: "sliders", run: () => app.showContext() },
    { label: "Reasoning effort…", hint: "how hard the model thinks", glyph: "bolt", run: () => app.showEffort() },
    { label: "Compact conversation", hint: "free up context", glyph: "zap", run: send("/compact") },
    ...s.modes.map((m) => ({ label: `Permission mode: ${m.name}`, hint: m.help, glyph: "shield", run: () => app.setMode(m.name) })),
    { label: "Show changes (diff)", glyph: "diff", run: () => diffDialog() },
    { label: "Undo last file changes", glyph: "undo", run: () => app.undo() },
    { label: "Review my changes", hint: "only uncommitted changes · needs Git", glyph: "eye", run: send("/review") },
    { label: "Run tests and fix failures", glyph: "check", run: send("/test") },
    { label: "Find and fix vulnerabilities", hint: "just /secure · whole project · no Git needed", glyph: "shield", run: send("/secure") },
    { label: "Security report only", hint: "no edits, no commands", glyph: "shield", run: send("/secure --report") },
    { label: "Commit changes", glyph: "git", run: send("/commit") },
    { label: "Generate AGENTS.md", glyph: "file", run: send("/init") },
    { label: "Debug a problem…", glyph: "alert", run: fill("/debug ") },
    { label: "Research on the web…", glyph: "globe", run: fill("/web ") },
    { label: "Rename this chat", glyph: "pencil", run: () => app.renameCurrent() },
    { label: "Clear all chats…", hint: "every saved chat, from every project", glyph: "trash", run: () => app.clearAllChats() },
    { label: "Show the agent's todo list", glyph: "list", run: send("/todos") },
    { label: "Skills…", glyph: "sparkle", run: () => app.showSkills() },
    { label: "Tools…", glyph: "terminal", run: () => app.showTools() },
    { label: "Providers…", glyph: "server", run: () => providersDialog(app) },
    { label: "MCP servers…", hint: "status, errors, tools · reconnect", glyph: "plug", run: () => app.showMcp() },
    { label: "Expand / collapse all tool output", hint: "Alt+T", glyph: "eye", run: () => app.toggleTools() },
    { label: "Toggle light / dark theme", glyph: "sun", run: () => app.toggleTheme() },
    { label: "Toggle sidebar", hint: `${MOD}+B`, glyph: "panel", run: () => app.toggleSidebar() },
    { label: "Help and keyboard shortcuts", hint: "?", glyph: "keyboard", run: () => app.showHelp() },
  ];
  const known = new Set(["help", "model", "providers", "mode", "init", "test", "debug", "web", "review", "secure", "commit", "diff", "undo", "compact", "new", "rename", "clear-chats", "todos", "tools", "mcp", "skills", "about", "effort"]);
  const items = [
    ...base,
    ...app.commands.filter((c) => !known.has(c.name)).map((c) => ({ label: `/${c.name}`, hint: c.description, glyph: "terminal", run: () => app.runCommand(c) })),
    ...app.chats.filter((c) => !c.current).slice(0, 30).map((c) => ({ label: `Open chat: ${c.title}`, hint: c.here ? "" : c.workspace_name, glyph: "folder", run: () => app.openChat(c.id, c.here ? undefined : c.workspace) })),
  ];
  const input = h("input", { type: "text", class: "field search", placeholder: "Search actions, commands and chats…", "aria-label": "Command palette" });
  const list = h("div", { class: "picker-list", role: "listbox" });
  let shown = [], index = 0;
  const render = () => {
    clear(list);
    const q = input.value.trim();
    shown = items.map((it) => ({ it, sc: fuzzy(q, it.label) })).filter((x) => x.sc !== null).sort((a, b) => b.sc - a.sc).slice(0, 40).map((x) => x.it);
    index = Math.min(index, Math.max(0, shown.length - 1));
    shown.forEach((it, i) => list.append(h("button", { type: "button", class: "picker-item" + (i === index ? " active" : ""), dataset: { i },
      onclick: () => run(it), onmousemove: () => { index = i; mark(); } },
    icon(it.glyph, 14), h("span", { class: "pi-name", text: it.label }), it.hint ? h("span", { class: "pi-hint", text: it.hint }) : null)));
    if (!shown.length) list.append(h("div", { class: "empty", text: "Nothing matches." }));
  };
  const mark = () => { list.querySelectorAll(".picker-item").forEach((el) => el.classList.toggle("active", Number(el.dataset.i) === index)); list.querySelector(".active")?.scrollIntoView({ block: "nearest" }); };
  const run = (it) => { dlg.close(); setTimeout(() => it.run(), 130); };
  input.addEventListener("input", () => { index = 0; render(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); index = Math.min(shown.length - 1, index + 1); mark(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); index = Math.max(0, index - 1); mark(); }
    else if (e.key === "Enter" && shown[index]) { e.preventDefault(); run(shown[index]); }
  });
  const dlg = openDialog({ title: "Command palette", glyph: "search", width: 600, className: "picker palette", body: [input, list] });
  render();
}
