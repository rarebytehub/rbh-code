
import { h, icon, clear, copyText, fmtDuration, fmtTask, linkify } from "./util.js";
import { renderMarkdown } from "./markdown.js";
import { mascot } from "./mascot.js";

const WAITING = "";

const TOOL_ICON = {
  read_file: "file", view_image: "file", list_dir: "folder", glob: "search", grep: "search", edit_file: "pencil", write_file: "pencil",
  run_command: "terminal", read_output: "terminal", stop: "ban", run_tests: "check", web_search: "globe", web_fetch: "globe", todo_write: "list", ask_user: "sparkle",
};
const TOOL_TONE = {
  read_file: "read", view_image: "read", list_dir: "read", glob: "read", grep: "read", web_search: "read", web_fetch: "read",
  edit_file: "write", write_file: "write", run_command: "exec", read_output: "exec", stop: "exec", run_tests: "exec", todo_write: "plan", ask_user: "plan",
};
const toneOf = (name) => TOOL_TONE[name] || (name.startsWith("git_") ? "plan" : "read");
const iconOf = (name) => TOOL_ICON[name] || (name.startsWith("git_") ? "git" : "zap");

const META = /^(diff --git|index |\+\+\+ |--- |new file|deleted file|similarity|rename |old mode|new mode|Binary files?|GIT binary)/;
function classify(lines) {
  let inHunk = false;
  return lines.map((line) => {
    if (line.startsWith("diff --git ")) { inHunk = false; return "meta"; }
    if (line.startsWith("@@")) { inHunk = true; return "hunk"; }
    if (!inHunk) return META.test(line) ? "meta" : "ctx";
    return line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx";
  });
}

export function diffStat(text) {
  const lines = (text || "").split("\n");
  let add = 0, del = 0;
  classify(lines).forEach((c) => { if (c === "add") add++; else if (c === "del") del++; });
  return { add, del };
}

const unquote = (p) => p.replace(/^"(.*)"$/, "$1");
const side = (p) => unquote(p.split("\t")[0]).replace(/^[ab]\//, "");
export function splitDiff(text) {
  const raw = (text || "").split("\n");
  const files = [];
  let cur = null;
  for (let i = 0; i < raw.length; i++) {
    const line = raw[i];
    const git = /^diff --git "?a\/(.+?)"? "?b\/(.+?)"?$/.exec(line);
    if (git || /^diff --git /.test(line) || (line.startsWith("--- ") && raw[i + 1]?.startsWith("+++ ") && (!cur || cur.sawPlus))) {
      cur = { name: git ? unquote(git[2]) : "", status: "modified", binary: false, lines: [], sawPlus: false };
      files.push(cur);
    }
    if (!cur) continue;
    cur.lines.push(line);
    if (cur.sawHunk) continue;
    if (line.startsWith("@@")) cur.sawHunk = true;
    else if (line.startsWith("new file mode")) cur.status = "added";
    else if (line.startsWith("deleted file mode")) cur.status = "deleted";
    else if (line.startsWith("rename from ")) { cur.status = "renamed"; cur.from = unquote(line.slice(12)); }
    else if (line.startsWith("rename to ")) cur.name = unquote(line.slice(10));
    else if (/^(Binary files? |GIT binary patch)/.test(line)) cur.binary = true;
    else if (line.startsWith("--- ")) {
      if (line.startsWith("--- /dev/null")) cur.status = "added"; else if (!cur.name) cur.name = side(line.slice(4));
    } else if (line.startsWith("+++ ")) {
      cur.sawPlus = true;
      if (line.startsWith("+++ /dev/null")) cur.status = "deleted"; else if (cur.status !== "renamed") cur.name = side(line.slice(4));
    }
  }
  for (const f of files) {
    while (f.lines.length && f.lines[f.lines.length - 1] === "") f.lines.pop();
    if (!f.name) f.name = "(unknown file)";
    delete f.sawPlus; delete f.sawHunk;
  }
  return files;
}

export const looksLikeDiff = (text) => /^(diff --git |@@ .* @@|--- .+\n\+\+\+ )/m.test(text || "");

export function renderDiff(text, max = 500) {
  const lines = (text || "").split("\n");
  const kinds = classify(lines);
  const box = h("div", { class: "diff" });
  const draw = (from, to) => {
    const frag = document.createDocumentFragment();
    for (let i = from; i < Math.min(to, lines.length); i++) frag.append(h("div", { class: `dl ${kinds[i]}`, text: lines[i] || " " }));
    return frag;
  };
  box.append(draw(0, max));
  if (lines.length > max) {
    const more = h("button", { type: "button", class: "diff-more", text: `Show ${lines.length - max} more lines`, onclick: () => { more.remove(); box.append(draw(max, lines.length)); } });
    box.append(more);
  }
  return box;
}

export class Thread {
  constructor(root, scroller, { onSuggest, onStick, onAnswer, onReply }) {
    this.root = root;
    this.scroller = scroller;
    this.onSuggest = onSuggest;
    this.onStick = onStick;
    this.onAnswer = onAnswer;
    this.onReply = onReply;
    this.stick = true;
    this.busy = false;
    this.activity = WAITING;
    // An upward scroll away from the bottom is the user, so stop auto-follow. Reaching the bottom resumes it.
    this._lastTop = scroller.scrollTop;
    scroller.addEventListener("scroll", () => {
      const top = scroller.scrollTop;
      const gap = scroller.scrollHeight - top - scroller.clientHeight;
      const movedUp = top < this._lastTop - 1;
      this._lastTop = top;
      let near = this.stick;
      if (gap < 40) near = true;
      else if (movedUp) near = false;
      if (near !== this.stick) { this.stick = near; this.onStick?.(near); }
    }, { passive: true });
    root.addEventListener("click", (e) => {
      const urlBtn = e.target.closest("[data-copy-url]");
      if (urlBtn) {
        copyText(urlBtn.dataset.copyUrl).then((ok) => {
          urlBtn.textContent = ok ? "Copied" : "Failed";
          setTimeout(() => { urlBtn.textContent = "Copy"; }, 1400);
        });
        return;
      }
      const btn = e.target.closest("[data-copy]");
      if (!btn) return;
      const code = btn.closest(".codeblock")?.querySelector("code");
      if (code) copyText(code.textContent).then((ok) => {
        btn.textContent = ok ? "Copied" : "Copy failed";
        setTimeout(() => { btn.textContent = "Copy"; }, 1400);
      });
    });
    this.reset();
  }

  reset() {
    clearInterval(this.thinkTimer);
    clear(this.root);
    this.turn = null; this.flow = null;
    this.text = null; this.think = null;
    this.cards = new Map(); this.pill = null;
    this.approvals = new Map();
    this.questions = new Map();
    this.hasContent = false;
    clearTimeout(this.cheerTimer);
    this.cheer = null; this.mood = "pending"; this.replaying = false;
    this.bit = mascot({ size: 44, state: "pending" });
    this.tail = h("div", { class: "tail", hidden: true }, this.bit, h("span", { class: "tail-label", text: WAITING }));
    this.root.append(this.tail);
    this.welcome = null;
  }

  setWelcome(state) {
    this.welcomeState = state;
    if (this.hasContent) return;
    this.welcome?.remove();
    const bit = mascot({ size: 56, state: "wave" }).track();
    bit.classList.add("hero");
    bit.title = "Hi, I'm Bit";
    bit.addEventListener("click", () => bit.react("happy", 1600));
    this.welcome = h("div", { class: "welcome" },
      bit,
      h("div", { class: "welcome-brand", "aria-label": "RBH Code" }, h("span", { class: "wm" }, "R"), h("span", { class: "wm-blue" }, "B"), h("span", { class: "wm" }, "H Code")),
      h("h1", { class: "welcome-title", text: "What can I help you build?" }),
      h("p", { class: "welcome-ws", title: state?.workspace || "" }, icon("folder", 13), h("span", { text: state?.workspace_name || "" })));
    this.root.insertBefore(this.welcome, this.tail);
  }

  get isEmpty() { return !this.hasContent; }

  toggleAllTools() {
    const heads = [...this.root.querySelectorAll(".tool-head")];
    const open = heads.some((el) => el.getAttribute("aria-expanded") !== "true");
    for (const el of heads) if ((el.getAttribute("aria-expanded") === "true") !== open) el.click();
  }

  _content() {
    if (!this.hasContent) { this.hasContent = true; this.welcome?.remove(); this.welcome = null; }
  }

  _place(el) { this.root.insertBefore(el, this.tail); }

  follow(force = false) {
    if (!force && !this.stick) return;
    cancelAnimationFrame(this._raf);
    this._raf = requestAnimationFrame(() => {
      this.scroller.scrollTop = this.scroller.scrollHeight;
      this._lastTop = this.scroller.scrollTop;
    });
  }

  scrollEnd() { this.stick = true; this.onStick?.(true); this.follow(true); }

  setBusy(busy) {
    if (busy && !this.busy) { this.mood = "pending"; this.activity = WAITING; this._uncheer(); }
    this.busy = busy;
    this._tail();
  }

  _uncheer() { clearTimeout(this.cheerTimer); this.cheer = null; }

  _cheerFor(mood, label) {
    this._uncheer();
    this.cheer = { mood, label };
    this.cheerTimer = setTimeout(() => { this.cheer = null; this._tail(); }, mood === "error" ? 4000 : 2600);
  }

  _tail() {
    this.tail.hidden = !((this.busy && !this.text?.streaming) || this.cheer);
    this.bit.set(this.cheer ? this.cheer.mood : this.mood);
    this.tail.querySelector(".tail-label").textContent = this.cheer ? this.cheer.label : this.activity;
    this.root.append(this.tail);
    if (!this.tail.hidden) this.follow();
  }

  _flow() {
    this._content();
    if (!this.flow) {
      this.flow = h("div", { class: "flow" });
      this.turn = this.flow;
      this._place(this.flow);
    }
    return this.flow;
  }

  addUser(text, attachments = [], files = []) {
    this._content();
    this.flow = null; this.turn = null; this.text = null; this.think = null;
    const isCmd = text.startsWith("/");
    const chips = [...attachments, ...files].map((n) => h("span", { class: "att" }, icon("clip", 12), n));
    const bubble = h("div", { class: "bubble" + (isCmd ? " cmd" : "") },
      chips.length ? h("div", { class: "atts" }, chips) : null,
      text ? h("div", { class: "utext", text }) : null);
    this._place(h("div", { class: "msg user" }, bubble));
    this.follow(true);
    this.stick = true;
  }

  loadMessages(messages) {
    for (const m of messages) {
      if (m.role === "user") this.addUser(m.text, m.images, m.files);
      else if (m.role === "notice") this._noticeEl(m.level, m.message);
      else if (m.role === "assistant") {
        if (m.thinking && m.thinking.trim()) this._addThought(m.thinking, m.thinking_seconds);
        if (m.text && m.text.trim()) { this._ensureText(); this._renderText(m.text); this._endText(); }
        for (const t of m.tools || []) {
          this._addTool(t, { done: true });
          if (t.approval) this._flow().append(h("div", { class: "approval resolved" }, approvalLine(t.approval.decision, t.approval.label, t.approval.detail)));
        }
      }
      if (m.task) this._addTask(m.task);
    }
    this.follow(true);
  }

  _ensureText() {
    if (this.text) return this.text;
    this._endThinking();
    const el = h("div", { class: "md" });
    this._flow().append(el);
    this.text = { el, buf: "", streaming: true, queued: false };
    return this.text;
  }

  _renderText(text) {
    const t = this.text;
    t.buf = text;
    t.el.innerHTML = renderMarkdown(t.buf);
  }

  _appendText(chunk) {
    const t = this._ensureText();
    t.buf += chunk;
    if (!t.queued) {
      t.queued = true;
      requestAnimationFrame(() => {
        t.queued = false;
        if (!t.streaming) return;
        t.el.innerHTML = renderMarkdown(t.buf);
        t.el.classList.add("streaming");
        this.follow();
      });
    }
  }

  _endText() {
    const t = this.text;
    if (!t) return;
    t.streaming = false;
    t.el.innerHTML = renderMarkdown(t.buf);
    t.el.classList.remove("streaming");
    if (!t.buf.trim()) t.el.remove();
    this.text = null;
  }

  _ensureThinking(startedAt) {
    if (this.think) return this.think;
    this._endText();
    const label = h("span", { class: "think-label", text: "Thinking" });
    const body = h("div", { class: "think-body" });
    const head = h("button", { type: "button", class: "think-head", onclick: () => el.classList.toggle("open") },
      icon("right", 12, "chev"), label, h("span", { class: "think-time" }));
    const el = h("div", { class: "think live" }, head, body);
    this._flow().append(el);
    this.think = { el, body, label, time: head.querySelector(".think-time"), start: startedAt ?? Date.now(), text: "" };
    clearInterval(this.thinkTimer);
    const tick = () => { if (this.think) this.think.time.textContent = fmtDuration(Date.now() - this.think.start); };
    this.thinkTimer = setInterval(tick, 1000);
    tick();
    return this.think;
  }

  _addThought(text, seconds) {
    const label = h("span", { class: "think-label", text: "Thought" });
    const body = h("div", { class: "think-body", text });
    const head = h("button", { type: "button", class: "think-head", onclick: () => el.classList.toggle("open") },
      icon("right", 12, "chev"), label,
      h("span", { class: "think-time", text: typeof seconds === "number" ? fmtDuration(seconds * 1000) : "" }));
    const el = h("div", { class: "think" }, head, body);
    this._flow().append(el);
  }

  _endThinking(seconds) {
    const t = this.think;
    if (!t) return;
    clearInterval(this.thinkTimer);
    t.el.classList.remove("live");
    t.label.textContent = "Thought";
    t.time.textContent = fmtDuration(typeof seconds === "number" ? seconds * 1000 : Date.now() - t.start);
    if (!t.text.trim()) t.el.remove();
    this.think = null;
  }

  _addTask(task) {
    const stopped = !!task.stopped;
    this._flow().append(h("div", { class: `task-time ${stopped ? "stopped" : "done"}` },
      icon(stopped ? "ban" : "check", 13),
      h("span", { class: "tt-words", text: stopped ? "Stopped after " : "Completed in " }),
      h("span", { class: "tt-dur", text: fmtTask(task.seconds) }),
      h("span", { class: "tt-rule" })));
  }

  _addTool(info, { done = false } = {}) {
    this._endText();
    this._endThinking();
    this._clearPill();
    const card = new ToolCard(info, done);
    const flow = this._flow();
    let group = flow.lastElementChild;
    if (!group || !group.classList.contains("tools")) { group = h("div", { class: "tools" }); flow.append(group); }
    group.append(card.el);
    this.cards.set(info.id, card);
    this.activity = done ? this.activity : info.label;
    return card;
  }

  _clearPill() { this.pill?.remove(); this.pill = null; }

  apply(ev) {
    switch (ev.type) {
      case "turn_start": break;
      case "user_message": this._uncheer(); this.addUser(ev.text, ev.attachments || []); break;
      case "thinking": this.activity = WAITING; this.mood = "pending"; break;
      case "thinking_delta": {
        const t = this._ensureThinking(this.replaying && ev.at ? ev.at + (this.clockSkew || 0) : undefined);
        t.text += ev.text;
        t.body.textContent = t.text;
        this.activity = "Thinking"; this.mood = "thinking";
        this.follow();
        break;
      }
      case "thinking_end": this._endThinking(ev.seconds); break;
      case "text_delta": this.activity = "Writing"; this.mood = "writing"; this._appendText(ev.text); break;
      case "reply_from_reasoning": {
        if (this.think) { this.think.text = ""; this._endThinking(); }
        this._appendText(ev.text);
        break;
      }
      case "end_text": this._endText(); break;
      case "tool_streaming":
        this._endText(); this._endThinking();
        this.activity = ev.label || `Preparing ${ev.name.replace(/_/g, " ")}`; this.mood = "working";
        break;
      case "tool_call": this.mood = "working"; this._addTool({ ...ev, status: "running" }); break;
      case "tool_result": {
        const card = this.cards.get(ev.id);
        if (card) card.finish(ev.output, ev.is_error);
        this.activity = WAITING; this.mood = "pending";
        break;
      }
      case "tool_denied": {
        const card = this.cards.get(ev.id);
        if (card) card.deny(ev.message);
        else this.notice("warn", ev.message);
        break;
      }
      case "notice": this.notice(ev.level, ev.message); break;
      case "output": this.output(ev.text); break;
      case "approval_request": this.approval(ev); break;
      case "approval_resolved": this.resolveApproval(ev); break;
      case "question_request": this.question(ev); break;
      case "question_resolved": this.resolveQuestion(ev); break;
      case "turn_end": this.finishTurn(ev.task); break;
      default: return;
    }
    this._tail();
    this.follow();
  }

  finishTurn(task) {
    this._endText();
    this._endThinking();
    this._clearPill();
    if (task && !this.replaying) this._addTask(task);
    const cancelled = [...this.cards.values()].some((c) => c.status === "running") || this.approvals.size > 0 || this.questions.size > 0;
    if (!this.replaying && !cancelled && this.hasContent) {
      this._cheerFor(this.sawError ? "error" : "happy", this.sawError ? "Something went wrong" : "Done");
    }
    this.sawError = false;
    for (const card of this.cards.values()) card.interrupt();
    for (const [id, a] of this.approvals) a.el.remove(), this.approvals.delete(id);
    for (const [id, q] of this.questions) q.el.remove(), this.questions.delete(id);
    this.flow = null; this.turn = null;
    this.busy = false;
  }

  notice(level, message) {
    if (level === "error") this.sawError = true;
    this._noticeEl(level, message);
  }

  _noticeEl(level, message) {
    const ic = level === "error" ? "ban" : level === "warn" ? "alert" : "sparkle";
    this._flow().append(h("div", { class: `notice ${level}` }, icon(ic, 14), h("span", { text: message })));
  }

  output(text) {
    const body = looksLikeDiff(text) ? renderDiff(text) : h("pre", { class: "plain" }, ...linkify(text));
    this._flow().append(h("div", { class: "output" }, body));
  }

  approval(ev) {
    this._endText(); this._endThinking();
    const danger = !!ev.dangerous;
    const feedback = h("input", { type: "text", class: "ap-feedback", placeholder: "Or say what to do instead and press Enter", "aria-label": "Feedback for the agent" });
    const send = (decision, fb) => { this.onAnswer?.(ev.id, decision, fb); };
    const btn = (cls, label, key, decision) =>
      h("button", { type: "button", class: `btn ${cls}`, onclick: () => send(decision) }, label, h("kbd", { text: key }));
    const actions = h("div", { class: "ap-actions" },
      btn("primary", "Allow", "Y", "allow"),
      ev.remember_label ? btn("ghost", ev.remember_label, "A", "allow_always") : null,
      btn("quiet", "Deny", "N", "deny"));
    feedback.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && feedback.value.trim()) { e.preventDefault(); send("deny", feedback.value.trim()); }
      e.stopPropagation();
    });
    const detail = ev.command != null
      ? h("pre", { class: "ap-cmd" }, h("span", { class: "prompt", text: "$ " }), ev.command)
      : h("div", { class: "ap-summary", text: ev.summary || "" });
    const el = h("div", { class: "approval" + (danger ? " danger" : ""), tabindex: "-1" },
      h("div", { class: "ap-head" },
        h("strong", { text: danger ? `Allow ${ev.label.toLowerCase()}? This one looks dangerous.` : `Allow ${ev.label.toLowerCase()}?` })),
      detail,
      ev.command != null && ev.summary && ev.summary !== ev.command ? h("div", { class: "ap-summary", text: ev.summary }) : null,
      ev.preview ? renderDiff(ev.preview, 200) : null,
      actions, feedback);
    this._flow().append(el);
    this.approvals.set(ev.id, { el, ev });
    this.activity = "Waiting for you"; this.mood = "waiting";
    el.scrollIntoView({ block: "nearest" });
    if (!document.hidden) el.focus({ preventScroll: true });
  }

  resolveApproval(ev) {
    const a = this.approvals.get(ev.id);
    if (!a) return;
    a.el.replaceChildren(approvalLine(ev.decision, a.ev.label, a.ev.command || a.ev.summary || ""));
    a.el.classList.add("resolved");
    this.approvals.delete(ev.id);
    this.activity = ev.decision === "deny" ? WAITING : "Running"; this.mood = ev.decision === "deny" ? "pending" : "working";
  }

  question(ev) {
    this._endText(); this._endThinking();
    const reply = (answer) => { this.onReply?.(ev.id, answer); };
    const options = Array.isArray(ev.options) ? ev.options : [];
    const input = h("input", { type: "text", class: "ap-feedback q-input", placeholder: options.length ? "Or type your own answer and press Enter" : "Type your answer and press Enter", "aria-label": "Your answer" });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && input.value.trim()) { e.preventDefault(); reply(input.value.trim()); }
      else if (e.key === "Escape") { e.preventDefault(); reply(null); }
      e.stopPropagation();
    });
    const choices = options.length
      ? h("div", { class: "q-options" }, ...options.map((text, i) =>
          h("button", { type: "button", class: "btn ghost q-option", onclick: () => reply(text) },
            i < 9 ? h("kbd", { text: String(i + 1) }) : null, h("span", { text }))))
      : null;
    const send = h("button", { type: "button", class: "btn primary", onclick: () => { if (input.value.trim()) reply(input.value.trim()); else input.focus(); } }, "Send");
    const skip = h("button", { type: "button", class: "btn quiet", onclick: () => reply(null) }, "Skip", h("kbd", { text: "Esc" }));
    const el = h("div", { class: "approval question", tabindex: "-1" },
      h("div", { class: "ap-head" }, icon("sparkle", 14), h("strong", { text: ev.question })),
      ev.reason ? h("div", { class: "ap-summary", text: `Why it asks: ${ev.reason}` }) : null,
      choices,
      input,
      h("div", { class: "ap-actions" }, send, skip));
    this._flow().append(el);
    this.questions.set(ev.id, { el, ev });
    this.activity = "Waiting for you"; this.mood = "waiting";
    el.scrollIntoView({ block: "nearest" });
    if (!document.hidden) (options.length ? el : input).focus({ preventScroll: true });
  }

  resolveQuestion(ev) {
    const q = this.questions.get(ev.id);
    if (!q) return;
    const answered = typeof ev.answer === "string" && ev.answer !== "";
    q.el.replaceChildren(
      h("div", { class: `ap-done ${answered ? "allowed" : "denied"}` }, icon(answered ? "check" : "ban", 14),
        h("span", { text: answered ? `${q.ev.question} → ${ev.answer}` : `Skipped: ${q.ev.question}` })));
    q.el.classList.add("resolved");
    this.questions.delete(ev.id);
    this.activity = WAITING; this.mood = answered ? "working" : "pending";
  }

  get pendingQuestion() {
    const last = [...this.questions.keys()].pop();
    return last ? { id: last, ...this.questions.get(last) } : null;
  }

  get pendingApproval() {
    const last = [...this.approvals.keys()].pop();
    return last ? { id: last, ...this.approvals.get(last) } : null;
  }
}

function approvalLine(decision, label, detail) {
  const words = { allow: "Allowed", allow_always: "Allowed, and remembered", deny: "Denied" }[decision] || "Answered";
  const denied = decision === "deny";
  return h("div", { class: `ap-done ${denied ? "denied" : "allowed"}` }, icon(denied ? "ban" : "check", 14),
    h("span", { title: detail || "", text: `${words}: ${label}${detail ? " · " + detail : ""}` }));
}

class ToolCard {
  constructor(info, done) {
    this.info = info;
    const ended = done && ["error", "denied", "interrupted"].includes(info.status) ? info.status : null;
    this.status = ended || (info.status === "running" && !done ? "running" : "done");
    this.stateEl = h("span", { class: "tool-state" });
    this.statEl = h("span", { class: "tool-stat" });
    this.body = h("div", { class: "tool-body" });
    this.errEl = null;
    const head = h("button", { type: "button", class: "tool-head", onclick: () => this.toggle(), "aria-expanded": "false" },
      h("span", { class: "tool-ic" }, icon(iconOf(info.name), 15)),
      h("span", { class: "tool-label", text: info.label }),
      h("span", { class: "tool-summary", text: info.summary || "" }),
      this.statEl, this.stateEl);
    this.head = head;
    this.el = h("div", { class: `tool tone-${toneOf(info.name)}`, dataset: { status: this.status } }, head, this.body);
    this.preview = info.preview || null;
    if (this.preview) {
      const s = diffStat(this.preview);
      if (s.add || s.del) this.statEl.append(h("span", { class: "plus", text: `+${s.add}` }), h("span", { class: "minus", text: `−${s.del}` }));
    }
    this._state();
    if (done && this.status === "denied") { this._fill("", false); this.deny(info.output || "Denied."); }
    else if (done && this.status === "interrupted") this._fill("", false);
    else if (info.output !== undefined && done) this._fill(info.output, info.is_error);
    else if (this.preview) this._fill("", false);
  }

  _state() {
    clear(this.stateEl);
    const s = this.status;
    this.el.dataset.status = s;
    if (s === "running") this.stateEl.append(h("span", { class: "spin" }));
    else if (s === "error") this.stateEl.append(icon("x", 14));
    else if (s === "denied") this.stateEl.append(icon("ban", 14));
    else if (s === "interrupted") this.stateEl.append(icon("ban", 14));
  }

  _fill(output, isError) {
    clear(this.body);
    if (this.preview) this.body.append(renderDiff(this.preview, 300));
    if (output) {
      const lines = output.split("\n");
      this.body.append(h("pre", { class: "tool-out" + (isError ? " err" : ""), text: output }));
      if (isError) {
        this.errEl?.remove();
        this.errEl = h("div", { class: "tool-err", text: lines.slice(0, 3).join("\n") });
        this.el.append(this.errEl);
      }
    }
    if (!this.body.firstChild) this.head.classList.add("no-body");
    else this.head.classList.remove("no-body");
  }

  toggle() {
    const open = this.el.classList.toggle("open");
    this.head.setAttribute("aria-expanded", String(open));
  }

  finish(output, isError) {
    this.status = isError ? "error" : "done";
    this._state();
    this._fill(output, isError);
  }

  deny(message) {
    this.status = "denied";
    this._state();
    this.errEl?.remove();
    this.errEl = h("div", { class: "tool-err denied", text: message });
    this.el.append(this.errEl);
  }

  interrupt() {
    if (this.status !== "running") return;
    this.status = "interrupted";
    this._state();
  }
}
