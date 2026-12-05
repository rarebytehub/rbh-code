
import { h, icon, clear, debounce, fuzzy, MOD } from "./util.js";
import { api, upload } from "./api.js";
import { attachmentViewer } from "./panels.js";

const HISTORY_KEY = "rbhcode-history";

export class Composer {
  constructor(root, { onSend, onCancel, onModel, onEffort, onMode, onModeMenu, toast }) {
    this.root = root;
    this.onSend = onSend; this.onCancel = onCancel; this.onModel = onModel; this.onEffort = onEffort; this.onMode = onMode; this.onModeMenu = onModeMenu; this.toast = toast;
    this.busy = false;
    this.state = null;
    this.attachments = [];
    this.commands = [];
    this.modelNames = [];
    this.menu = null;
    this.history = this._loadHistory();
    this.histIndex = -1;
    this._build();
  }

  _loadHistory() {
    try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]").slice(-50); } catch { return []; }
  }

  _saveHistory(text) {
    this.history = [...this.history.filter((t) => t !== text), text].slice(-50);
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(this.history)); } catch {}
  }

  _build() {
    this.input = h("textarea", { class: "input", rows: "1", placeholder: "Ask for a change or a question", "aria-label": "Message", spellcheck: "true", autocomplete: "off" });
    this.fileInput = h("input", { type: "file", multiple: true, hidden: true, onchange: () => { this.addFiles([...this.fileInput.files]); this.fileInput.value = ""; } });
    this.chips = h("div", { class: "chips-row", hidden: true });
    this.menuEl = h("div", { class: "menu", role: "listbox", hidden: true });
    this.sendBtn = h("button", { type: "button", class: "send", title: "Send (Enter)", "aria-label": "Send", onclick: () => this.submit() }, icon("up", 18));
    this.attachBtn = h("button", { type: "button", class: "iconbtn", title: "Attach images or text files", "aria-label": "Attach", onclick: () => this.fileInput.click() }, icon("clip", 18));
    this.modeBtn = h("button", { type: "button", class: "chipbtn mode-pill", title: "Permission mode (Shift+Tab cycles)", "aria-haspopup": "menu", onclick: () => this.onModeMenu?.(this.modeBtn) });
    this.modelBtn = h("button", { type: "button", class: "chipbtn model-pill", title: `Switch model (${MOD}+/)`, onclick: () => this.onModel?.() });
    this.effortBtn = h("button", { type: "button", class: "chipbtn effort-pill", title: "Reasoning effort", onclick: () => this.onEffort?.() });
    this.box = h("div", { class: "composer" },
      this.chips,
      this.input,
      h("div", { class: "composer-bar" }, this.attachBtn, this.modeBtn, this.modelBtn, this.effortBtn, h("span", { class: "grow" }), this.sendBtn),
      this.fileInput);
    this.drop = h("div", { class: "dropzone", hidden: true }, icon("clip", 22), h("span", { text: "Drop images or text files to attach" }));
    this.root.append(this.menuEl, this.box, this.drop);

    this.input.addEventListener("input", () => { this.histIndex = -1; this._resize(); this._complete(); });
    this.input.addEventListener("keydown", (e) => this._key(e));
    this.input.addEventListener("click", () => this._complete());
    this.input.addEventListener("blur", () => setTimeout(() => this._closeMenu(), 120));
    this.input.addEventListener("paste", (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) { e.preventDefault(); this.addFiles(files); }
    });
    let depth = 0;
    window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { depth++; this.drop.hidden = false; } });
    window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) this.drop.hidden = true; });
    window.addEventListener("dragover", (e) => { if (e.dataTransfer?.types?.includes("Files")) e.preventDefault(); });
    window.addEventListener("drop", (e) => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault(); depth = 0; this.drop.hidden = true;
      this.addFiles([...e.dataTransfer.files]);
    });
    this.refresh();
  }

  focus() { this.input.focus(); }
  get value() { return this.input.value; }
  setValue(text, { send = false } = {}) {
    this.input.value = text; this._resize(); this.focus();
    this.input.setSelectionRange(text.length, text.length);
    if (send) this.submit();
  }

  setState(state) { this.state = state; this.refresh(); }
  setBusy(busy) { this.busy = busy; this.refresh(); }

  refresh() {
    const s = this.state;
    this.box.classList.toggle("busy", this.busy);
    clear(this.sendBtn);
    if (this.busy) {
      this.sendBtn.append(icon("stop", 16));
      this.sendBtn.title = "Stop (Esc)"; this.sendBtn.setAttribute("aria-label", "Stop");
      this.sendBtn.classList.add("stop");
      this.input.placeholder = "Working. Press Esc to stop.";
    } else {
      this.sendBtn.append(icon("up", 18));
      this.sendBtn.title = "Send (Enter)"; this.sendBtn.setAttribute("aria-label", "Send");
      this.sendBtn.classList.remove("stop");
      this.input.placeholder = window.matchMedia("(max-width: 600px)").matches
        ? "Message" : "Ask for a change or a question";
    }
    if (s) {
      clear(this.modeBtn); clear(this.modelBtn); clear(this.effortBtn);
      this.modeBtn.dataset.mode = s.mode;
      this.modeBtn.style.setProperty("--mode-color", s.modes?.find((m) => m.name === s.mode)?.color || "");
      this.modeBtn.append(s.mode);
      this.modelBtn.append(s.model, icon("down", 12));
      const r = s.reasoning || {};
      const effort = !r.supported ? "" : (r.effective || (r.default ? `auto (${r.default})` : "auto"));
      this.effortBtn.hidden = !effort;
      if (effort) this.effortBtn.append(effort);
    }
  }

  _resize() {
    const el = this.input;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 240) + "px";
  }

  async submit() {
    if (this.busy) { this.onCancel?.(); return; }
    const text = this.input.value.trim();
    if (!text && !this.attachments.length) return;
    if (this.attachments.some((a) => a.pending)) { this.toast?.("Wait for the attachment to finish uploading.", "warn"); return; }
    const ids = this.attachments.map((a) => a.id);
    if (text) this._saveHistory(text);
    const ok = this.onSend(text, ids);
    if (ok === false) return;
    this.input.value = ""; this.histIndex = -1; this._resize();
    this.attachments = []; this._renderChips(); this._closeMenu();
  }

  _key(e) {
    if (e.isComposing) return;
    if (this.menu) {
      if (e.key === "ArrowDown") { e.preventDefault(); this._move(1); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); this._move(-1); return; }
      if (e.key === "Enter" && !e.shiftKey && this._exact()) { e.preventDefault(); this._closeMenu(); this.submit(); return; }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) { e.preventDefault(); this._accept(); return; }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this._closeMenu(); return; }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.altKey) { e.preventDefault(); this.submit(); return; }
    if (e.key === "Tab" && e.shiftKey) { e.preventDefault(); this.onMode?.(); return; }
    const browsing = this.histIndex >= 0 && !this.input.value.slice(0, this.input.selectionStart).includes("\n");
    if (e.key === "ArrowUp" && (browsing || !this.input.value.trim()) && this.history.length) {
      e.preventDefault();
      this.histIndex = Math.min(this.history.length - 1, this.histIndex + 1);
      this.setValue(this.history[this.history.length - 1 - this.histIndex]);
    } else if (e.key === "ArrowDown" && this.histIndex >= 0) {
      e.preventDefault();
      this.histIndex -= 1;
      this.setValue(this.histIndex < 0 ? "" : this.history[this.history.length - 1 - this.histIndex]);
    }
  }

  _token() {
    const el = this.input, pos = el.selectionStart;
    const before = el.value.slice(0, pos);
    const start = Math.max(before.lastIndexOf(" "), before.lastIndexOf("\n"), before.lastIndexOf("\t")) + 1;
    return { before, start, end: pos, token: before.slice(start) };
  }

  _complete = debounce(async () => {
    const { before, start, end, token } = this._token();
    let items = [];
    if (token.startsWith("@")) {
      const q = token.slice(1);
      try { items = (await api("GET", `/api/files?q=${encodeURIComponent(q)}`)).files.map((f) => ({ label: f.path, meta: "", insert: `@${f.path} `, kind: "file" })); }
      catch { items = []; }
    } else if (before.startsWith("/") && !before.includes("\n")) {
      const sp = before.indexOf(" ");
      if (sp < 0) {
        const q = token.slice(1);
        items = this.commands.filter((c) => q || !c.skill)
          .map((c) => ({ c, s: fuzzy(q, c.name) })).filter((x) => x.s !== null)
          .sort((a, b) => b.s - a.s)
          .map(({ c }) => ({ label: `/${c.name}`, meta: c.description, hint: c.args, insert: `/${c.name} `, kind: "cmd" }));
      } else if (before.indexOf(" ") === before.lastIndexOf(" ")) {
        const cmd = before.slice(1, sp);
        if (cmd === "mode") items = (this.state?.modes || []).filter((m) => m.name.startsWith(token)).map((m) => ({ label: m.name, meta: m.help, insert: `${m.name}`, kind: "arg" }));
        if (cmd === "model") items = this.modelNames.map((m) => ({ m, s: fuzzy(token, m) })).filter((x) => x.s !== null).sort((a, b) => b.s - a.s).slice(0, 9).map(({ m }) => ({ label: m, meta: "", insert: m, kind: "arg" }));
      }
    }
    if (document.activeElement !== this.input) items = [];
    if (!items.length) { this._closeMenu(); return; }
    this.menu = { items, index: 0, start, end };
    this._renderMenu();
  }, 70);

  _renderMenu() {
    const m = this.menu;
    clear(this.menuEl);
    m.items.forEach((it, i) => {
      this.menuEl.append(h("div", {
        class: "menu-item" + (i === m.index ? " active" : ""), role: "option", "aria-selected": String(i === m.index),
        onmousedown: (e) => { e.preventDefault(); m.index = i; this._accept(); },
        onmousemove: (e) => this._hover(i, e),
      }, icon(it.kind === "file" ? "file" : it.kind === "cmd" ? "terminal" : "sliders", 14),
      h("span", { class: "mi-main" + (it.meta ? "" : " solo") },
        h("span", { class: "mi-label", text: it.label }),
        it.hint ? h("span", { class: "mi-hint", text: it.hint }) : null),
      it.meta ? h("span", { class: "mi-meta", text: it.meta }) : null));
    });
    this.menuEl.hidden = false;
    this.menuEl.querySelector(".active")?.scrollIntoView({ block: "nearest" });
  }

  _hover(i, e) {
    const m = this.menu; if (!m) return;
    const at = `${e.clientX},${e.clientY}`;
    if (at === this._lastPointer) return;
    this._lastPointer = at;
    if (m.index === i) return;
    m.index = i;
    this.menuEl.querySelectorAll(".menu-item").forEach((el, j) => {
      el.classList.toggle("active", j === i); el.setAttribute("aria-selected", String(j === i));
    });
  }

  _move(d) {
    const m = this.menu; m.index = (m.index + d + m.items.length) % m.items.length; this._renderMenu();
  }

  _accept() {
    const m = this.menu; if (!m) return;
    const it = m.items[m.index];
    const v = this.input.value;
    this.input.value = v.slice(0, m.start) + it.insert + v.slice(m.end);
    const pos = m.start + it.insert.length;
    this.input.setSelectionRange(pos, pos);
    this._closeMenu(); this._resize();
    if (it.kind === "cmd" || it.kind === "file") this._complete();
  }

  _exact() {
    const m = this.menu, it = m?.items[m.index];
    return !!it && it.kind === "cmd" && this.input.value.trim() === it.insert.trim();
  }

  _closeMenu() { this.menu = null; this.menuEl.hidden = true; }

  async addFiles(files) {
    for (const file of files) {
      if (this.attachments.length >= 10) { this.toast?.("You can attach up to 10 files per message.", "warn"); break; }
      const entry = { name: file.name || "pasted", pending: true, size: file.size, preview: file.type.startsWith("image/") ? URL.createObjectURL(file) : null };
      this.attachments.push(entry);
      this._renderChips();
      try {
        const r = await upload(file);
        Object.assign(entry, { id: r.id, name: r.name, describe: r.describe, kind: r.kind, pending: false });
      } catch (e) {
        this.attachments = this.attachments.filter((a) => a !== entry);
        this.toast?.(e.message, "error");
      }
      this._renderChips();
    }
  }

  _renderChips() {
    clear(this.chips);
    this.chips.hidden = !this.attachments.length;
    for (const a of this.attachments) {
      this.chips.append(h("div", { class: "achip" + (a.pending ? " pending" : "") },
        h("button", { type: "button", class: "achip-view", title: a.kind === "image" || a.preview ? "Preview" : a.name, "aria-label": `Preview ${a.name}`, disabled: !!a.pending, onclick: () => attachmentViewer({ ...a, url: a.id ? `/api/attachments/${encodeURIComponent(a.id)}` : null }) },
          a.preview ? h("img", { src: a.preview, alt: "" }) : icon("file", 16)),
        h("span", { class: "achip-name", text: a.name }),
        h("span", { class: "achip-meta", text: a.pending ? "uploading…" : a.describe || "" }),
        h("button", { type: "button", class: "achip-x", "aria-label": `Remove ${a.name}`, onclick: () => { this.attachments = this.attachments.filter((x) => x !== a); this._renderChips(); } }, icon("x", 12))));
    }
  }
}
