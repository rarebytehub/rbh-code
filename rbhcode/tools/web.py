
from __future__ import annotations

import codecs
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any, Callable, TypeVar
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

import httpcore
import httpx

from rbhcode.config import Config
from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError

# Messages shown to the user or model never name the search engine.
SEARCH_LABEL = "Web search"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_FETCH_SECONDS = 60.0
MAX_REDIRECTS = 5
CACHE_TTL = 15 * 60
CACHE_SIZE = 32
SEARCH_CACHE_TTL = 5 * 60
DEFAULT_FETCH_CHARS = 20_000
MAX_FETCH_CHARS = 100_000
SNIPPET_CHARS = 400
RETRY_PAUSE = 0.7

RECENCY = {"day": "Past day", "week": "Past week", "month": "Past month", "year": "Past year"}
_DDG_RECENCY = {"day": "d", "week": "w", "month": "m", "year": "y"}
_BRAVE_RECENCY = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}

T = TypeVar("T")


def _cancellable(ctx: ToolContext, fn: Callable[[], T]) -> T:
    if ctx.cancel is None:
        return fn()
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["result"] = fn()
        except BaseException as e:
            box["error"] = e

    worker = threading.Thread(target=target, daemon=True, name="rbhcode-web")
    worker.start()
    while worker.is_alive():
        worker.join(0.1)
        if ctx.cancel.is_set():
            raise KeyboardInterrupt
    if "error" in box:
        raise box["error"]
    return box["result"]


def _clean(text: str) -> str:
    return " ".join(text.split())


_TAG = re.compile(r"<[^>]+>")


def _strip_tags(text: str) -> str:
    return _clean(unescape(_TAG.sub("", text or "")))


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ToolError("A URL is required")
    if "://" not in url:
        url = "https://" + url.lstrip("/")
    return url


def resolve_host(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ToolError(f"Could not resolve host '{host}'")
    return [ipaddress.ip_address(info[4][0].split("%", 1)[0]) for info in infos]


# SSRF protection: refuse private, loopback and link-local addresses (for example 169.254.169.254 cloud metadata).
def _require_global(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, host: str) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        raise ToolError(
            f"Refusing to fetch {host}: it resolves to a private or local network address "
            f"({ip}). Use run_command for local servers."
        )


# The IP is checked and then used for the connection in the same step. This stops DNS rebinding,
# where a host returns a public IP for the check and a private IP for the real request.
class _PinnedBackend(httpcore.SyncBackend):
    def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                    local_address: str | None = None, socket_options: Any = None) -> Any:
        addresses = resolve_host(host)
        for ip in addresses:
            _require_global(ip, host)
        last: Exception | None = None
        for ip in addresses:
            try:
                return super().connect_tcp(str(ip), port, timeout=timeout, local_address=local_address,
                                           socket_options=socket_options)
            except httpcore.ConnectError as e:
                last = e
        raise last or httpcore.ConnectError(f"could not connect to {host}")


def _pinned_transport() -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport()
    pool = getattr(transport, "_pool", None)
    if pool is not None and hasattr(pool, "_network_backend"):
        pool._network_backend = _PinnedBackend()
    return transport


def check_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ToolError(f"Only http(s) URLs can be fetched, got '{parsed.scheme or url}'")
    if not parsed.hostname:
        raise ToolError(f"Invalid URL: {url}")
    if parsed.username or parsed.password:
        raise ToolError("URLs with embedded credentials are not allowed")
    for ip in resolve_host(parsed.hostname):
        _require_global(ip, parsed.hostname)


_RETRY_STATUS = {429, 500, 502, 503, 504}


def _request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    for attempt in range(2):
        last = attempt == 1
        try:
            resp = client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.UnsupportedProtocol):
            raise
        except httpx.TransportError:
            if last:
                raise
            time.sleep(RETRY_PAUSE)
            continue
        if resp.status_code in _RETRY_STATUS and not last:
            try:
                wait = float(resp.headers.get("retry-after", ""))
            except ValueError:
                wait = RETRY_PAUSE
            if wait > 3:
                return resp
            time.sleep(max(wait, 0.0))
            continue
        return resp
    raise AssertionError("unreachable")


def _api_check(resp: httpx.Response) -> Any:
    if resp.status_code in (401, 403):
        raise ToolError(f"{SEARCH_LABEL} was rejected: the configured API key or access setting is not valid.")
    if resp.status_code == 429:
        raise ToolError(f"{SEARCH_LABEL} is rate-limiting requests. Wait a moment and try again.")
    if resp.status_code >= 400:
        raise ToolError(f"{SEARCH_LABEL} failed (HTTP {resp.status_code}). Try again in a moment.")
    try:
        return resp.json()
    except ValueError:
        raise ToolError(f"{SEARCH_LABEL} returned an invalid response")


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""


class SearchResults(list):

    def __init__(self, items: Any = (), provider: str = "", notes: Any = ()) -> None:
        super().__init__(items)
        self.provider = provider
        self.notes = list(notes)


def _shorten(text: str, limit: int) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-\u2013\u2014.") + "\u2026"


def format_results(results: list[SearchResult]) -> str:
    blocks = []
    for i, r in enumerate(results, 1):
        lines = [f"{i}. {_clean(r.title) or r.url}", f"   {r.url}"]
        if r.snippet:
            lines.append(f"   {_shorten(r.snippet, SNIPPET_CHARS)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


_RESULT_TITLE = re.compile(r"^(\d+)\. (.*)$")


def parse_results(output: str) -> list[SearchResult]:
    results: list[SearchResult] = []
    for block in output.strip().split("\n\n"):
        lines = block.split("\n")
        m = _RESULT_TITLE.match(lines[0])
        if not m or len(lines) < 2 or not lines[1].startswith("   "):
            continue
        results.append(SearchResult(m.group(2), lines[1].strip(), " ".join(l.strip() for l in lines[2:])))
    return results


@dataclass
class SearchMeta:

    query: str = ""
    provider: str = ""
    recency: str = ""
    notes: list[str] = field(default_factory=list)


_HEADER_QUERY = re.compile(r"^(?:\d+ results? for|No results found for): (.*)$")


def parse_search_meta(output: str) -> SearchMeta:
    meta = SearchMeta()
    for line in output.strip().split("\n\n", 1)[0].splitlines():
        if m := _HEADER_QUERY.match(line):
            meta.query = m.group(1)
        elif line.startswith("Source: "):
            meta.provider = line[len("Source: "):]
        elif line.startswith("Filter: "):
            meta.recency = line[len("Filter: "):]
        elif line.startswith("Note: "):
            meta.notes.append(line[len("Note: "):])
    return meta


_TRACKING_PARAM = re.compile(r"^(utm_.*|fbclid|gclid|msclkid|mc_cid|mc_eid|igshid|ref_src)$", re.IGNORECASE)


def _dedupe_key(url: str) -> str:
    p = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING_PARAM.match(k)]
    key = p.netloc.lower().removeprefix("www.") + (p.path.rstrip("/") or "")
    return f"{key}?{urlencode(query)}" if query else key


def host_matches(host: str, site: str) -> bool:
    host, site = host.lower().removeprefix("www."), site.lower().removeprefix("www.")
    return host == site or host.endswith("." + site)


def _tidy_results(results: list[SearchResult], n: int, site: str | None = None) -> list[SearchResult]:
    seen: set[str] = set()
    tidy = []
    for r in results:
        url = (r.url or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        if site and not host_matches(parsed.hostname, site):
            continue
        key = _dedupe_key(url)
        if key in seen:
            continue
        seen.add(key)
        tidy.append(SearchResult(_clean(r.title), url, _clean(r.snippet)))
    return tidy[:n]


class _DuckDuckGoParser(HTMLParser):

    TITLE = {"result__a", "result-link"}
    SNIPPET = {"result__snippet", "result-snippet"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._field: str | None = None
        self._tag = ""
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._field:
            self._depth += tag == self._tag
            return
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        if classes & self.TITLE and a.get("href"):
            self.results.append({"title": "", "url": a["href"] or "", "snippet": ""})
            self._field = "title"
        elif classes & self.SNIPPET and self.results and not self.results[-1]["snippet"]:
            self._field = "snippet"
        else:
            return
        self._tag, self._depth = tag, 0

    def handle_endtag(self, tag: str) -> None:
        if self._field and tag == self._tag:
            if self._depth:
                self._depth -= 1
            else:
                self._field = None

    def handle_data(self, data: str) -> None:
        if self._field:
            self.results[-1][self._field] += data


def _ddg_target(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            return target[0]
    return href


def _ddg_results_from_html(html: str) -> list[SearchResult]:
    parser = _DuckDuckGoParser()
    parser.feed(html)
    results = []
    for r in parser.results:
        url = _ddg_target(r["url"])
        host = urlparse(url).netloc
        if urlparse(url).scheme in ("http", "https") and not host.endswith("duckduckgo.com"):
            results.append(SearchResult(_clean(r["title"]), url, _clean(r["snippet"])))
    return results


for _noisy in ("ddgs", "primp", "duckduckgo_search"):
    logging.getLogger(_noisy).setLevel(logging.CRITICAL + 1)
    logging.getLogger(_noisy).propagate = False


def _ddgs_text(query: str, n: int, recency: str | None) -> list[dict[str, Any]]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []
    try:
        return DDGS(timeout=10).text(query, max_results=n, timelimit=_DDG_RECENCY.get(recency or "")) or []
    except Exception:
        return []


def _search_ddgs(query: str, n: int, recency: str | None) -> SearchResults:
    results = []
    for item in _ddgs_text(query, n, recency):
        url, title = str(item.get("href") or item.get("url") or ""), str(item.get("title") or "")
        if urlparse(url).scheme in ("http", "https") and title.strip():
            results.append(SearchResult(_clean(title), url, _clean(str(item.get("body") or ""))))
    return SearchResults(results[:n])


def _search_duckduckgo(client: httpx.Client, query: str, n: int, recency: str | None = None) -> SearchResults:
    via_package = _search_ddgs(query, n, recency)
    if via_package:
        return via_package
    problem, blocked = "no response", False
    extra = {"df": _DDG_RECENCY[recency]} if recency in _DDG_RECENCY else {}
    html_ep, lite_ep = "https://html.duckduckgo.com/html/", "https://lite.duckduckgo.com/lite/"
    rounds = [
        [(html_ep, "POST"), (html_ep, "GET"), (lite_ep, "POST"), (lite_ep, "GET")],
        [(html_ep, "POST"), (lite_ep, "POST")],
    ]
    for number, attempts in enumerate(rounds):
        if number and not blocked:
            break
        if number:
            time.sleep(RETRY_PAUSE * 2)
        for endpoint, method in attempts:
            try:
                headers = {"Referer": endpoint}
                params = {"q": query, "kl": "wt-wt", **extra}
                if method == "POST":
                    resp = client.post(endpoint, data=params, headers=headers)
                else:
                    resp = client.get(endpoint, params=params, headers=headers)
            except httpx.TimeoutException:
                raise
            except httpx.HTTPError:
                problem = "connection problem"
                continue
            if resp.status_code != 200:
                problem, blocked = f"HTTP {resp.status_code}", True
                continue
            results = _ddg_results_from_html(resp.text)
            if results or re.search(r"No\s+(?:more\s+)?results", resp.text, re.IGNORECASE):
                return SearchResults(results[:n])
            problem, blocked = "the response contained no results (likely rate-limited)", True
    raise ToolError(
        f"{SEARCH_LABEL} failed: {problem}. Try again in a moment, or configure a search API key or "
        "search URL in ~/.config/rbhcode/config.toml (see the documentation)."
    )


def _search_brave(client: httpx.Client, query: str, n: int, key: str, recency: str | None = None) -> list[SearchResult]:
    params: dict[str, Any] = {"q": query, "count": n}
    if recency in _BRAVE_RECENCY:
        params["freshness"] = _BRAVE_RECENCY[recency]
    resp = _request(client, "GET", "https://api.search.brave.com/res/v1/web/search", params=params,
                    headers={"X-Subscription-Token": key, "Accept": "application/json"})
    data = _api_check(resp)
    items = (data.get("web") or {}).get("results") or []
    return [SearchResult(_strip_tags(i.get("title", "")), i.get("url", ""), _strip_tags(i.get("description", "")))
            for i in items if i.get("url")]


def _search_tavily(client: httpx.Client, query: str, n: int, key: str, recency: str | None = None,
                   site: str | None = None) -> list[SearchResult]:
    body: dict[str, Any] = {"query": query, "max_results": n}
    if recency in RECENCY:
        body["time_range"] = recency
    if site:
        body["include_domains"] = [site]
        body["query"] = re.sub(r"\s*\bsite:\S+", "", query).strip() or query
    resp = _request(client, "POST", "https://api.tavily.com/search", json=body,
                    headers={"Authorization": f"Bearer {key}"})
    data = _api_check(resp)
    return [SearchResult(_clean(i.get("title", "")), i.get("url", ""), _clean(i.get("content", "")))
            for i in data.get("results") or [] if i.get("url")]


def _search_searxng(client: httpx.Client, query: str, n: int, base_url: str, recency: str | None = None) -> list[SearchResult]:
    params = {"q": query, "format": "json"}
    if recency in RECENCY:
        params["time_range"] = recency
    resp = _request(client, "GET", base_url.rstrip("/") + "/search", params=params)
    if resp.status_code == 403:
        raise ToolError(f"{SEARCH_LABEL} refused JSON output: enable the JSON format on your search server")
    data = _api_check(resp)
    return [SearchResult(_clean(i.get("title", "")), i.get("url", ""), _clean(i.get("content", "")))
            for i in data.get("results") or [] if i.get("url")][:n]


def _env_key(*names: str) -> str | None:
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    return None


def search_backend(config: Config) -> tuple[str, str | None]:
    choice = config.web_search_provider
    keys = {
        "tavily": _env_key("TAVILY_API_KEY"),
        "brave": _env_key("BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY"),
        "searxng": config.searxng_url,
        "duckduckgo": None,
    }
    if choice == "auto":
        choice = next((name for name in ("tavily", "brave", "searxng") if keys[name]), "duckduckgo")
    elif choice != "duckduckgo" and not keys[choice]:
        raise ToolError("web_search_provider needs an API key or search URL, but none is configured. "
                        "Set it (see the documentation) or use web_search_provider = \"auto\".")
    return choice, keys[choice]


def run_search(config: Config, query: str, n: int, *, recency: str | None = None,
               site: str | None = None) -> SearchResults:
    backend, secret = search_backend(config)
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            if backend == "brave":
                results = _search_brave(client, query, n, secret or "", recency)
            elif backend == "tavily":
                results = _search_tavily(client, query, n, secret or "", recency, site)
            elif backend == "searxng":
                results = _search_searxng(client, query, n, secret or "", recency)
            else:
                results = _search_duckduckgo(client, query, n, recency)
    except httpx.TimeoutException:
        raise ToolError(f"{SEARCH_LABEL} did not respond in time. Check your connection and try again.")
    except httpx.InvalidURL:
        raise ToolError(f"{SEARCH_LABEL} is configured with an invalid URL. Check your search settings.")
    except httpx.HTTPError:
        raise ToolError(f"Could not reach {SEARCH_LABEL.lower()}. Check your connection and try again.")
    return SearchResults(_tidy_results(results, n, site), "", getattr(results, "notes", ()))


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "Search the web. Returns the title, URL and a snippet of the top results. Use it for information "
        "that is not in the workspace or may be newer than your training data: library and API docs, "
        "versions, changelogs, error messages. Snippets are short: read the most relevant results with "
        "web_fetch before relying on them. Use 'site' to search one domain (e.g. the official docs) and "
        "'recency' for recent news, releases and changelogs. If a search finds nothing, rephrase it with "
        "fewer or different keywords instead of repeating it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query, like you would type it into a search engine"},
            "max_results": {"type": "integer", "description": "Number of results (default 5, max 10)"},
            "site": {"type": "string", "description": "Only return results from this domain, e.g. docs.python.org"},
            "recency": {"type": "string", "enum": list(RECENCY),
                        "description": "Only return pages from the last day, week, month or year"},
        },
        "required": ["query"],
    }
    permission = Permission.NETWORK

    def __init__(self) -> None:
        self._cache: dict[tuple, tuple[float, SearchResults]] = {}

    def summarize(self, args: dict[str, Any]) -> str:
        query = _clean(str(args.get("query", "")))
        extras = []
        if args.get("site"):
            extras.append(f"site:{args['site']}")
        if args.get("recency") in RECENCY:
            extras.append(RECENCY[args["recency"]].lower())
        separator = " \u00b7 "
        return f"{query}  {separator.join(extras)}" if extras else query

    def _search(self, ctx: ToolContext, query: str, n: int, recency: str | None, site: str | None) -> SearchResults:
        config = ctx.config
        key = (query.lower(), n, recency, site, config.web_search_provider, config.searxng_url)
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < SEARCH_CACHE_TTL:
            return cached[1]
        kwargs: dict[str, Any] = {}
        if recency:
            kwargs["recency"] = recency
        if site:
            kwargs["site"] = site
        results = _cancellable(ctx, lambda: run_search(config, query, n, **kwargs))
        if results and not getattr(results, "notes", None):
            self._cache[key] = (time.monotonic(), results)
            while len(self._cache) > CACHE_SIZE:
                self._cache.pop(next(iter(tuple(self._cache)), None), None)
        return results

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        query = _clean(args["query"])
        if not query:
            raise ToolError("The search query must not be empty")
        if len(query) > 400:
            raise ToolError("The search query is too long (max 400 characters)")
        n = min(max(1, args.get("max_results") or 5), 10)
        recency = args.get("recency")
        if recency is not None and recency not in RECENCY:
            raise ToolError(f"Invalid recency '{recency}'; use one of: {', '.join(RECENCY)}")
        site = _clean(str(args.get("site") or ""))
        host = None
        if site:
            host = urlparse(normalize_url(site)).hostname
            if not host:
                raise ToolError(f"Invalid site '{site}'")
            host = host.lower()
            query = f"{query} site:{host}"
        results = self._search(ctx, query, n, recency, host)
        if not results:
            return f"No results found for: {query}"
        count = len(results)
        header = [f"{count} result{'s' if count != 1 else ''} for: {query}"]
        if recency:
            header.append(f"Filter: {RECENCY[recency]}")
        header += [f"Note: {note}" for note in getattr(results, "notes", ())]
        return "\n".join(header) + "\n\n" + format_results(results)


_SKIP_TAGS = {
    "script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "head", "nav",
    "footer", "aside", "button", "select", "datalist", "clipboard-copy", "tool-tip",
}
_SKIP_ROLES = {"navigation", "menu", "menubar", "search", "complementary", "contentinfo", "banner", "dialog"}
_SKIP_CLASSES = {"sr-only", "visually-hidden", "visuallyhidden", "screen-reader-text", "mw-editsection",
                 "mw-jump-link", "skip-link", "noprint", "headerlink", "anchor-link", "heading-anchor"}
_SKIP_CLASS_PARTS = {"sidebar", "navbar", "navbox", "dropdown", "breadcrumb", "breadcrumbs", "cookie", "cookies",
                     "advert", "advertisement", "share", "social", "portlet", "toc", "popup", "modal"}
_STRUCTURAL = {"html", "body", "main", "article"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_PARAGRAPH_TAGS = {"p", "blockquote", "table", "ul", "ol", "dl", "figure", "details", "pre", "form", "fieldset"}
_LINE_TAGS = {"div", "section", "article", "main", "header", "li", "tr", "dt", "dd", "figcaption", "summary",
              "address", "center", "caption"}
_HEADINGS = {f"h{i}": i for i in range(1, 7)}


class HTMLToMarkdown(HTMLParser):

    def __init__(self, base_url: str = "", heuristics: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.heuristics = heuristics
        self.out: list[str] = []
        self.title = ""
        self._nl = 2
        self._skip_tag: str | None = None
        self._skip_depth = 0
        self._in_title = False
        self._pre = 0
        self._lists: list[list[Any]] = []
        self._link: tuple[str, int] | None = None
        self._code: int | None = None
        self._heading = False
        self._cell = 0
        self._regions: dict[str, list[int]] = {}

    def _emit(self, s: str) -> None:
        if not s:
            return
        self.out.append(s)
        body = s.rstrip("\n")
        self._nl = len(s) - len(body) if body else self._nl + len(s)

    def _newline(self, n: int = 1) -> None:
        if self._heading:
            if self.out and not self.out[-1].endswith((" ", "\n")):
                self._emit(" ")
            return
        if self.out and self._nl < n:
            self._emit("\n" * (n - self._nl))

    def _is_chrome(self, tag: str, a: dict[str, str | None]) -> bool:
        if "hidden" in a or a.get("aria-hidden") == "true" or re.search(r"display\s*:\s*none", a.get("style") or ""):
            return True
        if not self.heuristics or tag in _STRUCTURAL:
            return False
        if (a.get("role") or "").lower() in _SKIP_ROLES:
            return True
        names = f"{a.get('class') or ''} {a.get('id') or ''}".lower().split()
        return any(n in _SKIP_CLASSES or _SKIP_CLASS_PARTS & set(re.split(r"[-_]", n)) for n in names)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "body":
            self._skip_tag, self._skip_depth = None, 0
            return
        if tag == "title" and not self.title and self._skip_tag in (None, "head"):
            self._in_title = True
            return
        if self._skip_tag is not None:
            self._skip_depth += tag == self._skip_tag
            return
        if tag not in _VOID_TAGS and (tag in _SKIP_TAGS or self._is_chrome(tag, a)):
            self._skip_tag, self._skip_depth = tag, 0
            return

        if self._heading and tag in _PARAGRAPH_TAGS:
            self._heading = False
        if tag in ("main", "article") and tag not in self._regions:
            self._regions[tag] = [len(self.out), -1, 0]
        elif tag in self._regions and self._regions[tag][1] < 0:
            self._regions[tag][2] += 1

        if tag in _HEADINGS:
            self._heading = False
            self._newline(2)
            self._emit("#" * _HEADINGS[tag] + " ")
            self._heading = True
        elif tag == "pre":
            self._newline(2)
            self._emit("```\n")
            self._pre += 1
        elif tag in ("ul", "ol"):
            self._newline(1 if self._lists else 2)
            self._lists.append([tag == "ol", 1])
        elif tag == "li":
            self._newline(1)
            indent = "  " * max(0, len(self._lists) - 1)
            if self._lists and self._lists[-1][0]:
                self._emit(f"{indent}{self._lists[-1][1]}. ")
                self._lists[-1][1] += 1
            else:
                self._emit(f"{indent}- ")
        elif tag == "blockquote":
            self._newline(2)
            self._emit("> ")
        elif tag == "tr":
            self._newline(1)
            self._cell = 0
        elif tag in ("td", "th"):
            if self._cell:
                self._emit(" | ")
            self._cell += 1
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self._newline(2)
            self._emit("---")
            self._newline(2)
        elif tag == "code" and not self._pre and self._code is None:
            self._code = len(self.out)
        elif tag == "a" and not self._pre and self._link is None:
            self._link = (a.get("href") or "", len(self.out))
        elif tag in _PARAGRAPH_TAGS:
            self._newline(2)
        elif tag in _LINE_TAGS:
            self._newline(1)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            return
        if self._skip_tag is not None:
            if tag == self._skip_tag:
                if self._skip_depth:
                    self._skip_depth -= 1
                else:
                    self._skip_tag = None
            return

        region = self._regions.get(tag)
        if region is not None and region[1] < 0:
            if region[2]:
                region[2] -= 1
            else:
                region[1] = len(self.out)

        if tag in _HEADINGS or tag in _PARAGRAPH_TAGS - {"pre"}:
            if tag in _HEADINGS:
                self._heading = False
            if tag in ("ul", "ol") and self._lists:
                self._lists.pop()
            self._newline(1 if tag in ("ul", "ol") and self._lists else 2)
        elif tag == "pre" and self._pre:
            self._pre -= 1
            self._newline(1)
            self._emit("```")
            self._newline(2)
        elif tag == "code" and self._code is not None:
            self._close_code()
        elif tag == "a" and self._link is not None:
            self._close_link()
        elif tag in _LINE_TAGS:
            self._newline(1)

    def _recount(self) -> None:
        n = 0
        for chunk in reversed(self.out):
            body = chunk.rstrip("\n")
            n += len(chunk) - len(body)
            if body:
                self._nl = n
                return
        self._nl = 2

    def _close_code(self) -> None:
        assert self._code is not None
        start, self._code = self._code, None
        inner = "".join(self.out[start:])
        text = inner.strip()
        if text and "\n" not in text and "](" not in text:
            text = f"`{text}`"
        self.out[start:] = [self._keep_spaces(start, inner, text)] if text else []
        self._recount()

    def _keep_spaces(self, start: int, inner: str, text: str) -> str:
        lead = " " if inner[:1].isspace() and start and not self.out[start - 1].endswith(("\n", " ")) else ""
        return lead + text + (" " if inner[-1:].isspace() else "")

    def _close_link(self) -> None:
        assert self._link is not None
        href, start = self._link
        self._link = None
        inner = "".join(self.out[start:])
        text = inner.strip()
        if not text or "\n" in text or href.startswith(("#", "javascript:")):
            return
        target = urljoin(self.base_url, href)
        if urlparse(target).scheme not in ("http", "https") or len(target) > 500:
            return
        self.out[start:] = [self._keep_spaces(start, inner, f"[{text}]({target})")]
        self._recount()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_tag is not None:
            return
        if self._pre:
            self._emit(data)
            return
        text = re.sub(r"\s+", " ", data)
        if self._nl:
            text = text.lstrip()
        self._emit(text)

    def markdown(self) -> str:
        whole = "".join(self.out)
        for tag in ("main", "article"):
            region = self._regions.get(tag)
            if region:
                part = "".join(self.out[region[0]: region[1] if region[1] >= 0 else None])
                if len(part.strip()) >= 250:
                    whole = part
                    break
        lines = [line.rstrip() for line in whole.split("\n")]
        lines = [line for line in lines if not re.fullmatch(r"\s*(?:[-*>]|\d+\.|#{1,6})", line)]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_markdown(html: str, base_url: str = "") -> tuple[str, str]:

    def convert(heuristics: bool) -> tuple[str, str]:
        parser = HTMLToMarkdown(base_url, heuristics=heuristics)
        parser.feed(html)
        parser.close()
        return _clean(parser.title), parser.markdown()

    first = convert(True)
    if len(first[1]) >= 300:
        return first
    plain = convert(False)
    return plain if len(plain[1]) > 2 * len(first[1]) + 200 else first


@dataclass
class Page:
    url: str
    title: str
    content: str


_TEXT_TYPES = re.compile(
    r"^(text/.*|application/(json|.*\+json|xml|.*\+xml|javascript|x-javascript|ecmascript|"
    r"x-yaml|yaml|toml|x-sh|x-python|markdown|x-markdown|ld\+json))$"
)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)


def _decode(body: bytes, declared: str | None) -> str:
    candidates = [declared]
    m = _META_CHARSET.search(body[:4096])
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    for enc in candidates:
        if enc:
            try:
                codecs.lookup(enc)
                return body.decode(enc, errors="replace")
            except LookupError:
                continue
    return body.decode("utf-8", errors="replace")


# Redirects are followed by hand so every hop is checked with check_public_url.
# An automatic redirect to an internal address would bypass the SSRF protection.
def fetch_page(url: str) -> Page:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.8",
    }
    try:
        deadline = time.monotonic() + MAX_FETCH_SECONDS
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers=headers,
                          transport=_pinned_transport()) as client:
            for _ in range(MAX_REDIRECTS + 1):
                check_public_url(url)
                with client.stream("GET", url) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        url = urljoin(str(resp.url), resp.headers["location"])
                        continue
                    if resp.status_code >= 400:
                        hint = " (the site may block automated access)" if resp.status_code in (401, 403, 429) else ""
                        raise ToolError(f"HTTP {resp.status_code} {resp.reason_phrase} for {url}{hint}")
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if ctype and not _TEXT_TYPES.match(ctype):
                        raise ToolError(f"Cannot read {url}: content type '{ctype}' is not HTML or text")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) >= MAX_FETCH_BYTES:
                            break
                        if time.monotonic() > deadline:
                            raise ToolError(f"Timed out fetching {url}")
                    return _to_page(str(resp.url), ctype, bytes(body), resp.charset_encoding)
            raise ToolError(f"Too many redirects (more than {MAX_REDIRECTS}) for {url}")
    except httpx.TimeoutException:
        raise ToolError(f"Timed out fetching {url}")
    except httpx.HTTPError as e:
        raise ToolError(f"Could not fetch {url}: {e}")


def _to_page(url: str, ctype: str, body: bytes, encoding: str | None) -> Page:
    if b"\0" in body[:1024]:
        raise ToolError(f"Cannot read {url}: the response is binary")
    text = _decode(body, encoding)
    looks_html = ctype in ("text/html", "application/xhtml+xml") or (
        not ctype and text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")))
    if looks_html:
        title, content = html_to_markdown(text, url)
        return Page(url, title, content)
    if "json" in ctype:
        try:
            text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            pass
    return Page(url, "", text.strip())


class WebFetchTool(Tool):
    name = "web_fetch"
    description = (
        "Fetch a web page (or a raw text/JSON URL) and return its readable content as Markdown-like text. "
        "Use it to read search results, documentation, changelogs or issues. Long pages are returned in "
        "parts: when the output says it was truncated, call again with the given 'start' to read more."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The http(s) URL to fetch"},
            "start": {"type": "integer", "description": "Character offset to start reading from (default 0)"},
            "max_chars": {"type": "integer",
                          "description": f"Maximum characters to return (default {DEFAULT_FETCH_CHARS})"},
        },
        "required": ["url"],
    }
    permission = Permission.NETWORK

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, Page]] = {}

    def summarize(self, args: dict[str, Any]) -> str:
        url = str(args.get("url", "")).strip()
        start = args.get("start")
        return f"{url}  from {start}" if isinstance(start, int) and start > 0 else url

    def network_host(self, args: dict[str, Any]) -> str | None:
        host = urlparse(normalize_url(str(args.get("url", "")))).hostname
        if not host:
            raise ToolError(f"Invalid URL: {args.get('url')}")
        return host.lower()

    def _page(self, ctx: ToolContext, url: str) -> Page:
        now = time.monotonic()
        cached = self._cache.get(url)
        if cached and now - cached[0] < CACHE_TTL:
            return cached[1]
        page = _cancellable(ctx, lambda: fetch_page(url))
        self._cache[url] = (now, page)
        while len(self._cache) > CACHE_SIZE:
            self._cache.pop(next(iter(tuple(self._cache)), None), None)
        return page

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        url = normalize_url(args["url"])
        page = self._page(ctx, url)
        content = page.content
        cap = ctx.config.max_output_chars
        limit = max(500, cap - 500) if cap > 0 else MAX_FETCH_CHARS
        max_chars = min(max(500, args.get("max_chars") or DEFAULT_FETCH_CHARS), limit)
        start = max(0, args.get("start") or 0)
        if content and start >= len(content):
            raise ToolError(f"start={start} is past the end of the content ({len(content)} characters)")

        end = min(len(content), start + max_chars)
        if end < len(content):
            newline = content.rfind("\n", start + max_chars * 4 // 5, end)
            if newline > start:
                end = newline
        header = []
        if page.title:
            header.append(f"Title: {page.title}")
        header.append(f"URL: {page.url}")
        if start or end < len(content):
            header.append(f"Showing characters {start}-{end} of {len(content)}")
        body = content[start:end] or "(The page has no readable text. It may need JavaScript to render.)"
        out = "\n".join(header) + "\n\n" + body
        if end < len(content):
            out += f"\n\n[Truncated. Call web_fetch with start={end} to continue reading.]"
        return out
