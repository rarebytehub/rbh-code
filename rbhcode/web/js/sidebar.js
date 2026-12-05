
import { h, icon, clear, brandMark, fuzzy, MOD } from "./util.js";
import { confirmDialog, promptDialog, toast, providersDialog } from "./dialogs.js";
import { api } from "./api.js";

export class Sidebar {
  constructor(root, app) {
    this.root = root; this.app = app; this.query = "";
    this.collapsed = new Set();
    try { const saved = JSON.parse(localStorage.getItem("rbhcode-collapsed") || "[]"); if (Array.isArray(saved)) this.collapsed = new Set(saved.filter((x) => typeof x === "string")); } catch {}
    this.list = h("nav", { class: "chat-list", "aria-label": "Saved chats" });
    this.search = h("input", { type: "search", class: "chat-search", placeholder: "Search chats", "aria-label": "Search chats" });
    this.search.addEventListener("input", () => { this.query = this.search.value; this.renderList(); });
    this.folder = h("div", { class: "ws-name" });
    this.path = h("div", { class: "ws-path" });
    this.closeBtn = h("button", { type: "button", class: "iconbtn side-toggle", title: `Close sidebar (${MOD}+B)`, "aria-label": "Close sidebar", "aria-controls": "sidebar", "aria-expanded": "true", onclick: () => app.toggleSidebar(false) }, icon("panel", 18));
    this.count = h("span", { class: "count" });
    this.mcpDot = h("span", { class: "mcp-badge", hidden: true });
    this.mcpBtn = h("button", { type: "button", class: "iconbtn mcp-btn", title: "MCP servers", "aria-label": "MCP servers", hidden: true,
      onclick: () => app.showMcp() }, icon("plug", 16), this.mcpDot);
    const inner = h("div", { class: "side-inner" });
    root.append(inner);
    inner.append(
      h("div", { class: "side-head" },
        h("div", { class: "brand" }, brandMark(24), h("span", { class: "brand-name" }, h("span", { class: "wm" }, "R"), h("span", { class: "wm-blue" }, "B"), h("span", { class: "wm" }, "H Code"))),
        this.closeBtn),
      h("button", { type: "button", class: "btn newchat", title: `New chat (${MOD}+Shift+O)`, onclick: () => app.newChat() },
        icon("plus", 15), h("span", { text: "New chat" })),
      h("div", { class: "search-wrap" }, icon("search", 14), this.search),
      this.list,
      h("div", { class: "side-foot" },
        h("div", { class: "ws", title: "Workspace" }, icon("folder", 16), h("div", { class: "ws-text" }, this.folder, this.path)),
        h("div", { class: "foot-actions" },
          this.mcpBtn,
          h("button", { type: "button", class: "iconbtn", title: "Skills", "aria-label": "Skills", onclick: () => app.showSkills() }, icon("sparkle", 16)),
          h("button", { type: "button", class: "iconbtn", title: "Providers", "aria-label": "Providers", onclick: () => providersDialog(app) }, icon("server", 16)),
          h("button", { type: "button", class: "iconbtn", title: "Help and shortcuts (?)", "aria-label": "Help", onclick: () => app.showHelp() }, icon("keyboard", 16)))),
      h("div", { class: "credit", text: "Built by Rare Byte Hub" }));
  }

  setOpen(open) {
    const label = open ? "Close sidebar" : "Open sidebar";
    this.closeBtn.setAttribute("aria-expanded", String(open));
    this.root.toggleAttribute("inert", !open);
    this.root.setAttribute("aria-hidden", String(!open));
    this.closeBtn.setAttribute("aria-label", label);
  }

  setState(state) {
    this.folder.textContent = state.workspace_name;
    this.path.textContent = state.workspace;
    this.path.title = state.workspace;
    this.busy = state.busy;
    this.setMcp(state.mcp);
    this.renderList();
  }

  setMcp(mcp) {
    this.mcpBtn.hidden = !mcp;
    if (!mcp) return;
    const level = mcp.failed ? "error" : mcp.starting ? "pending" : "";
    this.mcpDot.hidden = !level;
    this.mcpDot.dataset.level = level;
    const parts = [`${mcp.ready} of ${mcp.total} connected`];
    if (mcp.starting) parts.push(`${mcp.starting} connecting`);
    if (mcp.failed) parts.push(`${mcp.failed} failed`);
    this.mcpBtn.title = `MCP servers: ${parts.join(", ")}`;
    this.mcpBtn.setAttribute("aria-label", this.mcpBtn.title);
  }

  setChats(chats) { this.chats = chats; this.renderList(); }

  renderList() {
    clear(this.list);
    const q = this.query;
    const chats = (this.chats || []).filter((c) => !q || fuzzy(q, c.title) !== null || fuzzy(q, c.workspace_name) !== null);
    if (!chats.length) {
      this.list.append(h("div", { class: "empty small", text: q ? "No chats match." : "Your chats will appear here." }));
      return;
    }
    const groups = new Map();
    for (const c of chats) {
      if (!groups.has(c.workspace)) groups.set(c.workspace, { workspace: c.workspace, name: c.workspace_name, here: c.here, folder: c.folder, chats: [] });
      groups.get(c.workspace).chats.push(c);
    }
    const sections = [...groups.values()];
    for (const g of sections) {
      const collapsed = !q && this.collapsed.has(g.workspace);
      const open = !collapsed;
      this.list.append(h("button", {
        type: "button", class: "ws-group" + (g.here ? " here" : ""), title: g.workspace,
        "aria-expanded": String(open), "aria-label": `${g.name}, ${g.chats.length} chats`,
        onclick: () => this.toggleGroup(g),
      }, icon(open ? "down" : "right", 12), icon("folder", 13),
      h("span", { class: "ws-group-name", text: g.name }),
      g.here ? h("span", { class: "ws-group-tag", text: "current" }) : null,
      g.folder === "missing" ? h("span", { class: "ws-group-tag warn", text: "missing" }) : null,
      h("span", { class: "ws-group-count", text: String(g.chats.length) })));
      if (!open) continue;
      for (const c of g.chats) this.list.append(this.chatRow(c));
    }
  }

  toggleGroup(g) {
    if (this.collapsed.has(g.workspace)) this.collapsed.delete(g.workspace); else this.collapsed.add(g.workspace);
    try { localStorage.setItem("rbhcode-collapsed", JSON.stringify([...this.collapsed])); } catch {}
    this.renderList();
  }

  chatRow(c) {
    const running = c.current && this.busy;
    return h("div", { class: "chat" + (c.current ? " current" : ""), title: c.here ? c.title : `${c.title}\n${c.workspace}${c.folder === "missing" ? " (missing)" : ""}` },
      h("button", { type: "button", class: "chat-open", onclick: () => this.app.openChat(c.id, c.here ? undefined : c.workspace), "aria-current": c.current ? "true" : null },
        running ? h("span", { class: "spin sm" }) : null, h("span", { class: "chat-title", text: c.title })),
      h("div", { class: "chat-actions" },
        h("button", { type: "button", class: "iconbtn sm", title: "Rename", "aria-label": `Rename ${c.title}`, onclick: () => this.rename(c) }, icon("pencil", 13)),
        h("button", { type: "button", class: "iconbtn sm", title: "Delete", "aria-label": `Delete ${c.title}`, onclick: () => this.remove(c) }, icon("trash", 13))));
  }

  async rename(c) {
    const title = await promptDialog({ title: "Rename chat", label: "Title", value: c.title });
    if (!title) return;
    try { await api("PATCH", `/api/chats/${encodeURIComponent(c.id)}`, { title, workspace: c.workspace }); } catch (e) { toast(e.message, "error"); }
  }

  async remove(c) {
    if (!(await confirmDialog({ title: "Delete this chat?", message: `“${c.title}” will be deleted from this machine. This can't be undone.`, confirm: "Delete", danger: true }))) return;
    try { await api("DELETE", `/api/chats/${encodeURIComponent(c.id)}?workspace=${encodeURIComponent(c.workspace)}`); } catch (e) { toast(e.message, "error"); }
  }
}
