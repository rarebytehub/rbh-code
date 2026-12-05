
const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const md = new window.marked.Marked({ gfm: true, breaks: false });
md.use({
  renderer: {
    code(code, lang) {
      const language = (lang || "").trim().split(/\s+/)[0];
      let body;
      try {
        body = language && window.hljs.getLanguage(language)
          ? window.hljs.highlight(code, { language, ignoreIllegals: true }).value
          : esc(code);
      } catch { body = esc(code); }
      return `<div class="codeblock"><div class="codeblock-head"><span>${esc(language || "text")}</span>` +
        `<button type="button" class="codeblock-copy" data-copy>Copy</button></div>` +
        `<pre><code class="hljs">${body}</code></pre></div>`;
    },
    link(href, title, text) {
      const safe = /^https?:\/\/(?:[\w-]+\.)*rarebytehub\.com(?:[\/:?#]|$)/i.test(href || "") ? href : "";
      return safe ? `<a href="${esc(safe)}" target="_blank" rel="noopener noreferrer"${title ? ` title="${esc(title)}"` : ""}>${text}</a>` : text;
    },
    image(href, title, text) { return esc(text || ""); },
    table(header, body) { return `<div class="table-wrap"><table><thead>${header}</thead><tbody>${body}</tbody></table></div>`; },
  },
});

export function renderMarkdown(text) {
  const html = md.parse(text || "");
  return window.DOMPurify.sanitize(html, {
    ADD_ATTR: ["target", "data-copy"],
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|#|\/)/i,
    FORBID_TAGS: ["img", "picture", "source", "style", "form", "input", "textarea", "select", "link", "meta", "base", "svg", "math"],
    FORBID_ATTR: ["style", "srcset", "background", "formaction"],
  });
}
