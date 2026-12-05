
import { h, icon, clear, fmtTokens, MOD } from "./util.js";

export class TopBar {
  constructor(root, app) {
    this.root = root; this.app = app;
    this.title = h("button", { type: "button", class: "title", title: "Rename chat", onclick: () => app.renameCurrent() });
    this.ring = h("span", { class: "ring" });
    this.ctxText = h("span", { class: "ctx-text" });
    this.ctx = h("button", { type: "button", class: "ctx", title: "Context window", "aria-label": "Context window", onclick: () => app.showContext() }, this.ctxText, this.ring);
    this.conn = h("span", { class: "conn", title: "Connected" });
    this.diffBtn = h("button", { type: "button", class: "btn quiet sm", onclick: () => app.showDiff() }, icon("diff", 15), h("span", { class: "lbl-hide", text: "Changes" }));
    this.undoBtn = h("button", { type: "button", class: "btn quiet sm", onclick: () => app.undo() }, icon("undo", 15), h("span", { class: "lbl-hide", text: "Undo" }));
    this.menuBtn = h("button", { type: "button", class: "iconbtn menu-btn", title: `Open sidebar (${MOD}+B)`, "aria-label": "Open sidebar", "aria-controls": "sidebar", "aria-expanded": "false", onclick: () => app.toggleSidebar(true) }, icon("panel", 18));
    this.newBtn = h("button", { type: "button", class: "iconbtn new-btn", title: `New chat (${MOD}+Shift+O)`, "aria-label": "New chat", onclick: () => app.newChat() }, icon("plus", 18));
    this.helpBtn = h("button", { type: "button", class: "iconbtn", title: `Command palette (${MOD}+K)`, "aria-label": "Command palette", onclick: () => app.showPalette() }, icon("search", 17));
    root.append(
      this.menuBtn, this.newBtn,
      this.title, h("span", { class: "grow" }), this.ctx, this.diffBtn, this.undoBtn, this.helpBtn, this.conn);
  }

  setState(s) {
    this.title.textContent = s.session.title || "New chat";
    const { used, window: win, estimated } = s.context;
    const approx = estimated ? "~" : "";
    const known = used != null && !!win;
    const pct = known ? Math.min(1, used / win) : 0;
    const r = 7, c = 2 * Math.PI * r;
    clear(this.ring);
    if (known) this.ring.innerHTML = `<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="${r}" fill="none" stroke="var(--border-2)" stroke-width="2"/><circle cx="9" cy="9" r="${r}" fill="none" stroke="currentColor" stroke-width="2" stroke-dasharray="${(c * pct).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 9 9)"/></svg>`;
    else this.ring.append(icon("sliders", 15));
    this.ctx.dataset.level = pct > 0.9 ? "high" : pct > 0.7 ? "mid" : "low";
    this.ctxText.textContent = known ? `${approx}${fmtTokens(used)} of ${fmtTokens(win)}`
      : used ? `${approx}${fmtTokens(used)} used` : win ? `${fmtTokens(win)} window` : "";
    const lines = ["Click to change the context window"];
    if (known) lines.push(`Context: ${approx}${used.toLocaleString()} of ${win.toLocaleString()} tokens (${Math.round(pct * 100)}%)${estimated ? " · estimate until the model replies" : ""}`);
    else if (used) lines.push(`Context: ${approx}${used.toLocaleString()} tokens used`);
    else if (win) lines.push(`Context window: ${win.toLocaleString()} tokens`);
    if (s.usage) lines.push(`Tokens sent: ${s.usage.input.toLocaleString()} · received: ${s.usage.output.toLocaleString()}`);
    this.ctx.title = lines.join("\n");
    this.undoBtn.disabled = s.busy;
  }

  setSidebarOpen(open) { this.menuBtn.setAttribute("aria-expanded", String(open)); }

  setConnection(status) {
    this.conn.dataset.status = status;
    this.conn.title = { open: "Connected", closed: "Reconnecting…", refused: "Not signed in" }[status] || "";
  }
}

export class Plan {
  constructor(root) {
    this.root = root;
    this.open = true;
    this.root.hidden = true;
  }

  set(todos) {
    clear(this.root);
    this.root.hidden = !todos.length;
    if (!todos.length) return;
    const done = todos.filter((t) => t.status === "completed").length;
    const head = h("button", { type: "button", class: "plan-head", "aria-expanded": String(this.open), onclick: () => { this.open = !this.open; this.set(todos); } },
      icon("list", 15), h("strong", { text: "Plan" }), h("span", { class: "plan-count", text: `${done} of ${todos.length} done` }),
      h("span", { class: "plan-bar" }, h("i", { style: { width: `${(done / todos.length) * 100}%` } })),
      icon(this.open ? "down" : "right", 14));
    this.root.append(head);
    if (this.open) {
      this.root.append(h("ul", { class: "plan-list" }, todos.map((t) =>
        h("li", { class: `todo ${t.status}` }, h("span", { class: "todo-mark" }, t.status === "completed" ? icon("check", 12) : null), h("span", { text: t.content })))));
    }
  }
}
