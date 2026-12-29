// Offline UI check for the Dawnfold Desk reading workspace (/desk, /desk.js,
// /desk.css). Serves the real panel assets from this checkout through a local
// ephemeral HTTP server with the same strict self CSP and security headers as
// patchcue/sidebar.py, backed by synthetic mocked GET /api/issue,
// POST /api/search and POST /api/action responses. Never touches a real
// install, port 8765, a real database or the network.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const {randomUUID} = require("node:crypto");

const REPO_ROOT = path.resolve(__dirname, "..");
const PANEL_DIR = path.join(REPO_ROOT, "patchcue", "panel");
const DESK_HTML = fs.readFileSync(path.join(PANEL_DIR, "desk.htm"), "utf8");
const DESK_JS = fs.readFileSync(path.join(PANEL_DIR, "desk.js"), "utf8");
const DESK_CSS = fs.readFileSync(path.join(PANEL_DIR, "desk.css"), "utf8");
const HOST = "127.0.0.1";
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
  + "img-src 'self'; base-uri 'none'; form-action 'none'; "
  + "frame-ancestors 'self' chrome-extension:";
const DAY = 86400;
const shortFormat = new Intl.DateTimeFormat("en-US", {month: "short", day: "numeric"});
const fullFormat = new Intl.DateTimeFormat("en-US", {dateStyle: "medium", timeStyle: "short"});
const editionFormat = new Intl.DateTimeFormat("en-US", {dateStyle: "medium"});

let axeSource = null;
try {
  axeSource = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
} catch {
  axeSource = null;
}
const axeReport = {installed: Boolean(axeSource), scans: []};

/* ---------- Static source guards ---------- */

function assertStatic() {
  for (const [name, source] of [["desk.htm", DESK_HTML], ["desk.js", DESK_JS], ["desk.css", DESK_CSS]]) {
    assert.ok(source.length > 500, `${name} should not be empty`);
    assert.ok(!source.includes("\uFFFD"), `${name} must be valid UTF-8 text`);
  }
  assert.ok(DESK_HTML.startsWith("<!doctype html>"), "desk.htm should start with a doctype");
  assert.ok(DESK_HTML.includes('<html lang="en"'), "desk.htm should declare English");
  assert.ok(DESK_HTML.includes('data-theme="desk"'), "desk.htm should use the desk theme");
  assert.ok(DESK_HTML.includes('href="/desk.css"'), "desk.htm should load /desk.css");
  assert.ok(DESK_HTML.includes('src="/desk.js"'), "desk.htm should load /desk.js");
  assert.ok(DESK_HTML.includes('name="viewport"'), "desk.htm should declare a viewport");
  assert.ok(DESK_HTML.includes('name="color-scheme" content="light dark"'), "desk.htm should declare light and dark schemes");
  for (const marker of ["Dawnfold", "A personal newspaper", "Archive", "Saved", "Search", "Daily paper"]) {
    assert.ok(DESK_HTML.includes(marker), `desk.htm should include ${marker}`);
  }
  for (const forbidden of [
    "<style", " style=", " onclick=", " onerror=", " onload=", " onmouseover=", "<script>",
    "http://", "https://", "@import", "javascript:", "receipt-paper", "panel.js", "index.html",
    "localStorage", "sessionStorage",
  ]) {
    assert.ok(!DESK_HTML.includes(forbidden), `desk.htm must not contain ${forbidden}`);
  }
  // Only the two self-hosted desk assets may be loaded as subresources.
  const scripts = [...DESK_HTML.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map(match => match[1]);
  const styles = [...DESK_HTML.matchAll(/<link\b[^>]*\bhref="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(scripts, ["/desk.js"], "desk.htm should load exactly /desk.js");
  assert.deepEqual(styles, ["/desk.css"], "desk.htm should load exactly /desk.css");

  // The page must use only the three allowed API routes through the helper.
  const apiCalls = [...new Set([...DESK_JS.matchAll(/api\("([a-z-]+)"/g)].map(match => match[1]))].sort();
  assert.deepEqual(apiCalls, ["action", "issue", "search"], "desk.js should call only issue, search and action");
  assert.ok(DESK_JS.includes('fetch("/api/" + route'), "desk.js should build API URLs relative to the page");
  const endpointLiterals = [...DESK_JS.matchAll(/"\/api\/([a-z-]+)"/g)].map(match => match[1]);
  assert.deepEqual(endpointLiterals, [], "desk.js should not hard-code other API endpoints");
  assert.ok(DESK_JS.includes('cache: "no-store"'), "GET /api/issue should bypass the HTTP cache");
  assert.ok(DESK_JS.includes('"Content-Type": "application/json"'), "POST calls should send JSON");

  for (const forbidden of [
    "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
    "localStorage", "sessionStorage", "document.cookie", "XMLHttpRequest", "WebSocket",
    "EventSource", ".style.", 'setAttribute("style"', "http://", "https://", "@import",
    "javascript:alert", "window.note", "receipt-paper",
  ]) {
    assert.ok(!DESK_JS.includes(forbidden), `desk.js must not contain ${forbidden}`);
  }
  // Private snapshot fields must never be touched by the Desk.
  for (const field of ["note", "connections", "connectionHealth", "activity", "activityPersonalize",
    "keywords", "reason", "project", "skipped", "prefs", "health", "less", "issue"]) {
    assert.ok(!new RegExp(`\\.${field}\\b`).test(DESK_JS), `desk.js should not read snapshot.${field}`);
  }
  assert.ok(DESK_JS.includes("textContent"), "desk.js should write text with textContent");
  assert.ok(!/\.text\s*=\s*(?!textContent)/.test(DESK_JS), "desk.js should not assign raw HTML");
  assert.ok(DESK_JS.includes('api("issue")'), "desk.js should call GET /api/issue through api()");
  assert.ok(DESK_JS.includes('api("search",'), "desk.js should call POST /api/search through api()");
  assert.ok(DESK_JS.includes('api("action",'), "desk.js should call POST /api/action through api()");

  for (const marker of [
    "@media (prefers-color-scheme: dark)", "@media (min-width: 980px)", "@media (pointer: coarse)",
    "min-height: 44px", "overflow-wrap: anywhere", "clamp(", ":focus-visible", "[hidden]",
    "prefers-reduced-motion", "forced-colors", ".workspace[data-selection=\"none\"] .detail-pane",
    "position: sticky", "grid-template-columns", "env(safe-area-inset-left)", "env(safe-area-inset-right)",
  ]) {
    assert.ok(DESK_CSS.includes(marker), `desk.css should include ${marker}`);
  }
  for (const forbidden of ["@import", "url(", "http://", "https://", "expression(", "javascript:"]) {
    assert.ok(!DESK_CSS.includes(forbidden), `desk.css must not contain ${forbidden}`);
  }
  assert.ok(DESK_CSS.length > 4000 && DESK_CSS.length < 40000, `desk.css size looks unexpected: ${DESK_CSS.length}`);
}

/* ---------- Synthetic fixture and mock local server ---------- */

function buildFixture() {
  const now = Math.floor(Date.now() / 1000);
  const privateValues = {
    memo: "PrivateMemo-" + randomUUID(),
    project: "PrivateProject-" + randomUUID().slice(0, 12),
    folder: "C:\\PrivateFolder-" + randomUUID().slice(0, 12),
    keyword: "PrivateKeyword-" + randomUUID().slice(0, 12),
    direction: "PrivateDirection-" + randomUUID().slice(0, 12),
    skipped: "PrivateSkipped-" + randomUUID().slice(0, 12),
  };
  const topics = {
    world: "World",
    economy: "Business",
    technology: "Technology",
    science: "Science & Health",
    climate: "Climate",
    culture: "Culture",
    society: "Society",
    odd: '<img src=x onerror="window.__xss=5">Odd topic',
  };
  const sources = {
    bbc: {name: "BBC News", url: "https://feeds.bbci.co.uk/news/world/rss.xml", kind: "article"},
    dw: {name: "DW", url: "https://rss.dw.com/rdf/rss-en-all", kind: "article"},
    "guardian-environment": {
      name: "The Guardian · Environment",
      url: "https://www.theguardian.com/uk/environment/rss",
      kind: "article",
    },
    quanta: {name: "Quanta Magazine", url: "https://www.quantamagazine.org/feed/", kind: "article"},
    "odd-source": {
      name: '<img src=x onerror="window.__xss=6">Odd Publisher',
      url: "https://example.invalid/feed",
      kind: "article",
    },
    ted: {name: "TED-Ed", url: "https://www.youtube.com/feeds/videos.xml?channel_id=x", kind: "video"},
  };
  const archivedSources = {nyt: "The New York Times", rfi: "Radio France Internationale"};
  const identify = (number) => number.toString(16).padStart(24, "0");
  const make = (number, fields) => ({
    id: identify(number),
    title: fields.title,
    summary: fields.summary,
    at: fields.at === undefined ? now - number * 60 : fields.at,
    url: fields.url === undefined ? `https://example.invalid/story/${number}?ref=desk` : fields.url,
    source: fields.source || "bbc",
    topics: fields.topics || [fields.topic || "climate"],
    kind: fields.kind || "article",
    topic: fields.topic || (fields.topics && fields.topics[0]) || "climate",
    reason: "search",
    coverage: fields.coverage || [],
  });

  const archive = [];
  archive.push(make(1, {
    title: "Coastal cities approve a shared flood plan",
    summary: "Mayors along the delta agreed on a climate plan to fund new sea walls and restore wetlands.",
    topic: "climate", source: "bbc",
  }));
  archive.push(make(2, {
    title: "Orbital telescope finds water vapor on a nearby world",
    summary: "A synthetic observatory team reports a faint signature in the atmosphere of a temperate planet.",
    topic: "science", source: "quanta",
    coverage: [{
      source: "dw",
      title: "Independent astronomers repeat the atmospheric reading",
      url: "https://example.invalid/coverage/2",
    }],
  }));
  archive.push(make(3, {
    title: "How rivers carve deep canyons, explained",
    summary: "A short illustrated video walks through erosion over millions of years.",
    topic: "science", source: "ted", kind: "video",
  }));
  archive.push(make(4, {
    title: "Flood-watch sensors relay an Unbroken" + "X".repeat(72) + " reading across the delta",
    summary: "Synthetic climate summary with a long token " + "Y".repeat(96)
      + " followed by ordinary words about rainfall and river gauges.",
    topic: "climate", source: "guardian-environment",
  }));
  archive.push(make(5, {
    title: "Harbor museums reopen after a winter restoration",
    summary: "Curators reopened three galleries after repairs to roofs and rooms.",
    topic: "culture", source: "nyt",
  }));
  archive.push(make(6, {
    title: '<img src=x onerror="window.__xss=1"> Alert "quoted" & <script>window.__xss=2</script>',
    summary: '"><svg onload="window.__xss=3"></svg> text after markup',
    topic: "odd", source: "odd-source",
  }));
  archive.push(make(7, {
    title: "Story with an unusable link",
    summary: "The stored link uses a script scheme and must never become a live href.",
    topic: "world", source: "bbc", url: "javascript:window.__xss=7",
  }));
  for (let number = 9; number <= 29; number += 1) {
    archive.push(make(number, {
      title: `Climate brief ${number}: ${["tidal", "solar", "forest", "city"][number % 4]} update`,
      summary: `Synthetic climate summary ${number} covering a ${["warming", "drought", "flood", "wind"][number % 4]} report.`,
      topic: "climate",
      source: number % 2 === 0 ? "dw" : "bbc",
      at: number === 29 ? now - 40 * DAY : now - number * 60,
    }));
  }

  const issue = archive.slice(0, 6).map((story, index) => ({
    ...story,
    reason: index === 0 ? "follow" : index === 1 ? "recurring" : index === 2 ? "explore" : "edition",
    project: privateValues.project,
    keyword: privateValues.keyword,
  }));
  const savedBase = [archive[1], archive[4]];
  const saved = savedBase.map((story, index) => ({
    ...story,
    savedAt: now - index * 600,
    reason: index === 0 ? "follow" : "search",
    project: privateValues.project,
    keyword: privateValues.keyword,
    coverage: story.coverage || [],
  }));
  const local = new Date(now * 1000);
  const pad = (value) => String(value).padStart(2, "0");
  const day = `${local.getFullYear()}-${pad(local.getMonth() + 1)}-${pad(local.getDate())}`;
  const snapshot = {
    day,
    checked: day,
    updated: now,
    refreshing: false,
    prefs: {
      topics: ["science"], muted: [], explore: 1,
      sources: ["bbc", "dw", "guardian-environment", "quanta", "ted"],
      keywords: [privateValues.keyword],
    },
    health: {
      bbc: {status: "ok", lastSuccess: now, retryAt: 0, count: 3},
      dw: {status: "ok", lastSuccess: now, retryAt: 0, count: 2},
    },
    issue,
    saved,
    topics,
    sources,
    archivedSources,
    note: privateValues.memo,
    connections: [{
      id: "a".repeat(32), project: "b".repeat(24), host: "codex",
      root: privateValues.folder, label: privateValues.project,
    }],
    connectionHealth: {["a".repeat(32)]: {status: "ready", checked: now, lastSuccess: now}},
    activity: {
      recurring: ["science"],
      projects: [{
        id: "b".repeat(24), label: privateValues.project, status: "recent",
        lastActivity: now - 1800, completionAt: 0, newActivity: false,
        directions: [privateValues.direction],
      }],
    },
    activityPersonalize: true,
    opened: [archive[0].id],
    less: {},
    skipped: [{id: archive[4].id, title: privateValues.skipped}],
  };
  return {
    snapshot, archive, topics, sources, archivedSources, privateValues,
    savedIds: saved.map((story) => story.id),
  };
}

function startMockServer(options = {}) {
  const fixture = buildFixture();
  const state = {
    snapshot: fixture.snapshot,
    archive: fixture.archive,
    empty: false,
    delayIssue: options.delayIssue || 0,
    delaySearch: options.delaySearch || 0,
    failIssue: Boolean(options.failIssue),
    failNextSearch: 0,
    requests: [],
  };

  function currentTime() {
    return Math.floor(Date.now() / 1000);
  }

  function search(params) {
    if (state.empty) return {results: [], hasMore: false};
    const query = typeof params.query === "string" ? params.query.trim() : "";
    const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
    const topic = typeof params.topic === "string" ? params.topic : "";
    const source = typeof params.source === "string" ? params.source : "";
    const days = Number(params.days) || 0;
    const offset = Number(params.offset) || 0;
    const cutoff = currentTime() - days * DAY;
    const filtered = state.archive.filter(story => {
      if (topic && !story.topics.includes(topic)) return false;
      if (source && story.source !== source) return false;
      if (days && story.at < cutoff) return false;
      const haystack = (story.title + " " + story.summary).toLowerCase();
      return terms.every(term => haystack.includes(term));
    }).sort((first, second) => second.at - first.at || first.id.localeCompare(second.id));
    const page = filtered.slice(offset, offset + 20).map(story => ({
      ...story,
      topic: topic || story.topic || story.topics[0] || "",
      reason: "search",
      coverage: story.coverage || [],
    }));
    return {results: page, hasMore: filtered.length > offset + 20 && offset + 20 <= 10000};
  }

  function applyAction(payload) {
    const action = payload.action;
    const id = payload.id;
    const snapshot = state.snapshot;
    if (typeof id !== "string" || !/^[a-f0-9]{24}$/.test(id)) {
      return [400, {error: "Invalid story ID."}];
    }
    const savedIndex = snapshot.saved.findIndex(story => story.id === id);
    if (action === "read" || action === "unread") {
      const opened = new Set(snapshot.opened);
      if (action === "read") {
        const known = state.archive.some(story => story.id === id) || savedIndex >= 0;
        if (!known) return [400, {error: "This story is no longer available on this device."}];
        opened.add(id);
      } else {
        opened.delete(id);
      }
      snapshot.opened = [...opened];
      return [200, snapshot];
    }
    if (action === "save") {
      const existing = snapshot.issue.find(story => story.id === id)
        || state.archive.find(story => story.id === id);
      if (!existing) return [400, {error: "This story is no longer available on this device."}];
      if (savedIndex < 0) snapshot.saved = [{...existing, savedAt: currentTime()}, ...snapshot.saved];
      return [200, snapshot];
    }
    if (action === "unsave") {
      snapshot.saved = snapshot.saved.filter(story => story.id !== id);
      return [200, snapshot];
    }
    return [400, {error: "Unknown action."}];
  }

  const server = http.createServer((req, res) => {
    const origin = `http://${HOST}:${server.address().port}`;
    const url = new URL(req.url, origin);
    const entry = {method: req.method, path: url.pathname, at: Date.now()};
    state.requests.push(entry);

    const json = (status, body) => {
      if (res.writableEnded || res.destroyed) return;
      const bytes = Buffer.from(JSON.stringify(body), "utf8");
      res.writeHead(status, {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": bytes.length,
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": CSP,
      });
      res.end(bytes);
    };
    const asset = (media, bytes) => {
      if (res.writableEnded || res.destroyed) return;
      res.writeHead(200, {
        "Content-Type": media,
        "Content-Length": bytes.length,
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": CSP,
      });
      res.end(bytes);
    };

    if (req.method === "GET" && url.pathname === "/desk") {
      return asset("text/html; charset=utf-8", Buffer.from(DESK_HTML, "utf8"));
    }
    if (req.method === "GET" && url.pathname === "/desk.js") {
      return asset("text/javascript; charset=utf-8", Buffer.from(DESK_JS, "utf8"));
    }
    if (req.method === "GET" && url.pathname === "/desk.css") {
      return asset("text/css; charset=utf-8", Buffer.from(DESK_CSS, "utf8"));
    }
    if (req.method === "GET" && url.pathname === "/") {
      return asset("text/html; charset=utf-8", Buffer.from(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Daily paper</title></head>'
        + "<body><h1>Daily paper</h1></body></html>", "utf8"));
    }
    if (req.method === "GET" && url.pathname === "/favicon.ico") {
      res.writeHead(204, {"Cache-Control": "no-store"});
      res.end();
      return;
    }
    if (req.method === "GET" && url.pathname === "/api/issue") {
      if (state.failIssue) {
        entry.failed = true;
        req.socket.destroy();
        return undefined;
      }
      const respond = () => json(200, state.snapshot);
      return state.delayIssue ? setTimeout(respond, state.delayIssue) : respond();
    }
    if (req.method === "POST" && (url.pathname === "/api/search" || url.pathname === "/api/action")) {
      const contentType = String(req.headers["content-type"] || "").toLowerCase();
      if (req.headers.origin !== origin || !contentType.startsWith("application/json")) {
        return json(403, {error: "Requests must come from the reading page."});
      }
      const chunks = [];
      let size = 0;
      req.on("data", chunk => {
        size += chunk.length;
        if (size > 2 * 1024 * 1024) {
          req.destroy();
          return;
        }
        chunks.push(chunk);
      });
      req.on("end", () => {
        let payload;
        try {
          payload = JSON.parse(Buffer.concat(chunks).toString("utf8"));
        } catch {
          return json(400, {error: "Invalid data."});
        }
        if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
          return json(400, {error: "Invalid request."});
        }
        entry.body = payload;
        if (url.pathname === "/api/search") {
          if (state.failNextSearch > 0) {
            state.failNextSearch -= 1;
            return json(503, {error: "PatchCue couldn't read or write its local data."});
          }
          const respond = () => json(200, search(payload));
          return state.delaySearch ? setTimeout(respond, state.delaySearch) : respond();
        }
        const [status, body] = applyAction(payload);
        return json(status, body);
      });
      return undefined;
    }
    return json(404, {error: "Page not found."});
  });

  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, HOST, () => {
      const port = server.address().port;
      resolve({
        server, state, fixture, port,
        origin: `http://${HOST}:${port}`,
        search: params => search(params),
        close: () => new Promise(done => {
          if (typeof server.closeAllConnections === "function") server.closeAllConnections();
          server.close(() => done());
        }),
      });
    });
  });
}

/* ---------- Small helpers ---------- */

function httpGet(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, response => {
      const chunks = [];
      response.on("data", chunk => chunks.push(chunk));
      response.on("end", () => resolve({
        status: response.statusCode,
        headers: response.headers,
        bytes: Buffer.concat(chunks),
      }));
    });
    req.setTimeout(10000, () => req.destroy(new Error("Request timed out.")));
    req.on("error", reject);
  });
}

async function getText(page, selector) {
  return ((await page.locator(selector).first().textContent()) || "").trim();
}

async function waitForLoaded(page, count) {
  await page.waitForFunction(
    (want) => document.getElementById("main").getAttribute("aria-busy") !== "true"
      && document.querySelectorAll("#stories .card").length === want,
    count,
    {timeout: 20000},
  );
}

async function waitForState(page, title) {
  await page.waitForFunction(
    (want) => {
      const state = document.getElementById("state");
      return !state.hidden && document.getElementById("state-title").textContent.trim() === want;
    },
    title,
    {timeout: 20000},
  );
}

async function waitForText(page, selector, expected) {
  await page.waitForFunction(
    ([sel, want]) => {
      const node = document.querySelector(sel);
      return Boolean(node) && (node.textContent || "").trim() === want;
    },
    [selector, expected],
    {timeout: 20000},
  );
}

async function newContext(browser, origin, options = {}) {
  const context = await browser.newContext({
    viewport: options.viewport || {width: 1440, height: 960},
    locale: "en-US",
    colorScheme: options.colorScheme || "light",
    ...(options.mobile ? {isMobile: true, hasTouch: true, deviceScaleFactor: 2} : {}),
  });
  const external = [];
  const pageErrors = [];
  const consoleErrors = [];
  await context.route("**/*", route => {
    const url = route.request().url();
    if (url === origin || url.startsWith(origin + "/")) return route.continue();
    external.push(url);
    return route.abort();
  });
  await context.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", event => {
      window.__cspViolations.push(String(event.violatedDirective) + " " + String(event.blockedURI));
    });
  });
  const page = await context.newPage();
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.setDefaultTimeout(15000);
  page.setDefaultNavigationTimeout(30000);
  return {context, page, external, pageErrors, consoleErrors};
}

function measureLayout(page) {
  return page.evaluate(() => {
    const root = document.documentElement;
    const overflows = [];
    for (const node of document.body.querySelectorAll("*")) {
      if (node.closest("template") || node.closest("[hidden]")) continue;
      const rect = node.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0
          && (rect.right > window.innerWidth + 0.5 || rect.left < -0.5)) {
        overflows.push(`${node.tagName}.${node.className}:${(node.textContent || "").trim().slice(0, 32)}`);
      }
    }
    const targets = [];
    for (const node of document.querySelectorAll("button, a[href], select, input")) {
      if (node.closest("[hidden]") || node.closest("template")) continue;
      const rect = node.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0 || rect.top < 0) continue;
      targets.push({
        tag: node.tagName,
        name: (node.getAttribute("aria-label") || node.textContent || node.id || node.tagName).trim().slice(0, 48),
        width: rect.width,
        height: rect.height,
      });
    }
    return {
      innerWidth: window.innerWidth,
      clientWidth: root.clientWidth,
      scrollWidth: root.scrollWidth,
      bodyScrollWidth: document.body.scrollWidth,
      overflows,
      targets,
      bodyFont: parseFloat(getComputedStyle(document.body).fontSize),
      h1Font: parseFloat(getComputedStyle(document.getElementById("view-title")).fontSize),
    };
  });
}

function assertMobileLayout(layout, width, label) {
  assert.equal(layout.clientWidth, width, `${label}: layout viewport should be ${width}px`);
  assert.equal(layout.scrollWidth, layout.clientWidth, `${label}: horizontal overflow ${layout.scrollWidth} > ${layout.clientWidth}`);
  assert.ok(layout.bodyScrollWidth <= width, `${label}: body is wider than the viewport (${layout.bodyScrollWidth} > ${width})`);
  assert.deepEqual(layout.overflows, [], `${label}: elements cross the viewport edge`);
  assert.ok(layout.targets.length >= 5, `${label}: expected interactive targets`);
  for (const target of layout.targets) {
    assert.ok(target.height >= 44 - 0.5, `${label}: ${target.tag}.${target.name} height ${target.height} < 44px`);
    assert.ok(target.width >= 44 - 0.5, `${label}: ${target.tag}.${target.name} width ${target.width} < 44px`);
  }
}

function themeColors(page) {
  return page.evaluate(() => {
    const channels = value => (value.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
    const luminance = value => {
      const [r, g, b] = channels(value).map(channel => {
        const c = channel / 255;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const contrast = (first, second) => {
      const a = luminance(first), b = luminance(second);
      return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    };
    const bodyStyle = getComputedStyle(document.body);
    const background = bodyStyle.backgroundColor;
    const read = selector => {
      const node = document.querySelector(selector);
      return node ? getComputedStyle(node).color : "";
    };
    const solid = document.querySelector(".solid:not([hidden])");
    const solidStyle = solid ? getComputedStyle(solid) : null;
    const colors = {
      color: bodyStyle.color,
      heading: read("#view-title"),
      bodyCopy: read(".view-description"),
      muted: read(".brand-tagline"),
      link: read(".card-link:not([hidden])"),
    };
    return {
      background,
      colorScheme: getComputedStyle(document.documentElement).colorScheme || "",
      darkScheme: matchMedia("(prefers-color-scheme: dark)").matches,
      bgLuminance: luminance(background),
      colors,
      contrasts: {
        body: contrast(colors.color, background),
        heading: contrast(colors.heading, background),
        bodyCopy: contrast(colors.bodyCopy, background),
        muted: contrast(colors.muted, background),
        link: contrast(colors.link, background),
        solid: solidStyle ? contrast(solidStyle.color, solidStyle.backgroundColor) : 0,
      },
    };
  });
}

async function runAxe(page, label) {
  if (!axeSource) {
    console.log(`axe-core not installed; skipped automated accessibility scan for ${label}.`);
    axeReport.scans.push({label, status: "skipped"});
    return;
  }
  await page.evaluate(() => Promise.all(document.getAnimations().map(
    animation => animation.finished.catch(() => {}))));
  await page.evaluate(axeSource);
  const violations = await page.evaluate(async () => {
    const result = await axe.run(document, {
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
    });
    return result.violations.map(item => [item.id, item.nodes.map(node => node.target).slice(0, 4)]);
  });
  axeReport.scans.push({label, status: violations.length ? "failed" : "passed", violations});
  assert.deepEqual(violations, [], `Accessibility violations at ${label}`);
}

function assertNoPrivateText(text, fixture, label) {
  for (const [name, secret] of Object.entries(fixture.privateValues)) {
    assert.ok(!text.includes(secret), `${label}: leaked private ${name}`);
  }
  for (const marker of ["Why this story", "recent work on", "come up repeatedly", "conversations",
    "127.0.0.1", "localhost", "PrivateFolder", "PrivateMemo",
    "PrivateProject", "PrivateKeyword", "PrivateDirection", "PrivateSkipped"]) {
    assert.ok(!text.includes(marker), `${label}: contains ${marker}`);
  }
}

/* ---------- Desktop flow ---------- */

async function runDesktopFlow(browser, outputRoot, screenshots) {
  const app = await startMockServer({delayIssue: 1200, delaySearch: 450});
  const {state, fixture} = app;
  const io = await newContext(browser, app.origin, {viewport: {width: 1440, height: 960}, colorScheme: "light"});
  const {context, page, external, pageErrors, consoleErrors} = io;
  const summary = {};
  try {
    const assets = {};
    for (const [route, file] of [["/desk", "desk.htm"], ["/desk.js", "desk.js"], ["/desk.css", "desk.css"]]) {
      assets[route] = await httpGet(app.origin + route);
      assert.equal(assets[route].status, 200, `${route} should answer 200`);
      assert.equal(assets[route].headers["content-security-policy"], CSP, `${route} should use the strict self CSP`);
      assert.equal(assets[route].headers["x-content-type-options"], "nosniff");
      assert.equal(assets[route].headers["referrer-policy"], "no-referrer");
      assert.ok(assets[route].bytes.equals(fs.readFileSync(path.join(PANEL_DIR, file))),
        `${route} should serve the real panel/${file} bytes`);
    }
    assert.match(assets["/desk"].headers["content-type"], /^text\/html; charset=utf-8$/);
    assert.match(assets["/desk.js"].headers["content-type"], /^text\/javascript; charset=utf-8$/);
    assert.match(assets["/desk.css"].headers["content-type"], /^text\/css; charset=utf-8$/);

    // Loading states: first while /api/issue is pending, then while the archive loads.
    await page.goto(app.origin + "/desk", {waitUntil: "domcontentloaded"});
    assert.equal(await getText(page, "#view-title"), "Archive");
    assert.equal(await getText(page, "#state-title"), "Opening the Desk");
    assert.equal(await page.locator("#state").isVisible(), true);
    assert.equal(await page.locator("#tab-archive").isEnabled(), false);
    assert.equal(await page.locator("#stories .card").count(), 0);
    await waitForText(page, "#state-title", "Loading the archive");
    await page.locator("#tab-archive:enabled").waitFor();
    await waitForLoaded(page, 20);

    const archivePage1 = app.search({query: "", topic: "", source: "", days: 0, offset: 0});
    assert.equal(archivePage1.results.length, 20);
    assert.equal(archivePage1.hasMore, true);
    assert.equal(await getText(page, "#view-title"), "Archive");
    assert.match(await page.title(), /Dawnfold Desk/);
    assert.equal(await page.locator("#tab-archive").getAttribute("aria-current"), "page");
    assert.equal(await getText(page, "#list-status"), "20 stories shown");
    assert.equal(await page.locator("#more").isVisible(), true);
    assert.equal(await page.locator("#filters").isVisible(), true);
    assert.equal(await page.locator("#query-field").isVisible(), false);
    assert.equal(await getText(page, "#edition-date"),
      editionFormat.format(new Date(fixture.snapshot.day + "T12:00:00")));
    assert.equal(await page.locator("#detail").isVisible(), true);

    // Split view on desktop: list and sticky reading pane share the top row.
    const layout = await page.evaluate(() => {
      const rect = selector => {
        const box = document.querySelector(selector).getBoundingClientRect();
        return {left: box.left, right: box.right, top: box.top, width: box.width, height: box.height};
      };
      const style = getComputedStyle(document.querySelector(".detail-pane"));
      return {list: rect(".list-pane"), detail: rect(".detail-pane"), display: style.display, position: style.position};
    });
    assert.ok(layout.list.width > 450, `Desk list should be wide, got ${layout.list.width}`);
    assert.ok(layout.detail.width >= 320, `Reading pane should be usable, got ${layout.detail.width}`);
    assert.ok(layout.detail.left >= layout.list.right + 8,
      `Desktop split view should place the reading pane beside the list: ${JSON.stringify(layout)}`);
    assert.ok(Math.abs(layout.detail.top - layout.list.top) <= 40, "Split panes should share the top row");
    assert.equal(layout.display, "block");
    assert.equal(layout.position, "sticky");
    summary.splitLayout = layout;

    // First archive page content, selection and reading pane.
    const cards = page.locator("#stories .card");
    assert.equal(await cards.count(), 20);
    assert.equal(await cards.nth(0).getAttribute("data-id"), fixture.archive[0].id);
    const firstCard = cards.nth(0);
    assert.equal(await firstCard.locator(".card-select").textContent(), fixture.archive[0].title);
    assert.equal(await firstCard.locator(".card-source").textContent(), "BBC News");
    assert.equal(await firstCard.locator(".card-topic").textContent(), "Climate");
    assert.equal(await firstCard.locator(".card-link").textContent(), "Read original ↗");
    assert.equal(await firstCard.locator(".card-link").getAttribute("href"), fixture.archive[0].url);
    assert.equal(await firstCard.locator(".card-link").getAttribute("rel"), "noopener noreferrer");
    assert.equal(await firstCard.locator(".card-link").getAttribute("target"), "_blank");
    assert.equal(await firstCard.locator(".card-flag").isVisible(), true, "Opened fixture story should be marked read");
    const firstPublished = new Date(fixture.archive[0].at * 1000);
    assert.equal(await firstCard.locator("time").textContent(), shortFormat.format(firstPublished));
    assert.equal(await firstCard.locator("time").getAttribute("datetime"), firstPublished.toISOString());
    assert.equal(await cards.nth(1).locator(".card-source").textContent(), "Quanta Magazine");
    assert.equal(await cards.nth(1).locator(".card-topic").textContent(), "Science & Health");
    assert.equal(await cards.nth(1).locator(".bookmark").textContent(), "Saved");
    assert.equal(await cards.nth(1).locator(".bookmark").getAttribute("aria-pressed"), "true");
    assert.equal(await cards.nth(2).locator(".card-link").textContent(), "Watch video ↗");
    assert.equal(await cards.nth(2).locator(".card-source").textContent(), "TED-Ed");
    assert.equal(await cards.nth(4).locator(".card-source").textContent(), "The New York Times");
    assert.equal(await cards.nth(4).locator(".bookmark").textContent(), "Saved");

    assert.equal(await firstCard.locator(".card-select").getAttribute("aria-current"), "true");
    assert.equal(await page.locator("#workspace").getAttribute("data-selection"), "story");
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[0].title);
    assert.equal(await page.locator("#detail-summary").textContent(), fixture.archive[0].summary);
    assert.equal(await page.locator("#detail-source").textContent(), "BBC News");
    assert.equal(await page.locator("#detail-topic").textContent(), "Climate");
    assert.equal(await page.locator("#detail-link").textContent(), "Read original ↗");
    assert.equal(await page.locator("#detail-link").getAttribute("href"), fixture.archive[0].url);
    assert.equal(await page.locator("#detail-save").textContent(), "Save");
    assert.equal(await page.locator("#detail-save").getAttribute("aria-pressed"), "false");
    assert.equal(await page.locator("#detail-read").textContent(), "Mark unread");
    assert.equal(await page.locator("#detail-coverage").isVisible(), false);

    // Untrusted news text and publisher names stay literal text, never markup.
    assert.equal(await page.evaluate(() => window.__xss), undefined);
    assert.equal(await page.locator("#stories img, #stories svg, #stories script").count(), 0);
    const xssCard = page.locator(`#stories .card[data-id="${fixture.archive[5].id}"]`);
    assert.equal((await xssCard.locator(".card-select").textContent()), fixture.archive[5].title);
    assert.equal(await xssCard.locator(".card-source").textContent(), fixture.sources["odd-source"].name);
    assert.equal(await xssCard.locator(".card-topic").textContent(), fixture.topics.odd);
    await xssCard.locator(".card-select").click();
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[5].title);
    assert.equal(await page.locator("#detail-summary").textContent(), fixture.archive[5].summary);
    assert.equal(await page.locator("#detail-source").textContent(), fixture.sources["odd-source"].name);
    assert.equal(await page.evaluate(() => window.__xss), undefined);
    assert.equal(await page.locator("#detail img, #detail svg, #detail script").count(), 0);

    // Non-http(s) links are hidden and never reach an href.
    const badLink = page.locator(`#stories .card[data-id="${fixture.archive[6].id}"] .card-link`);
    assert.equal(await badLink.isVisible(), false);
    assert.equal(await badLink.getAttribute("href"), null);
    await page.locator(`#stories .card[data-id="${fixture.archive[6].id}"] .card-select`).click();
    assert.equal(await page.locator("#detail-link").isVisible(), false);
    assert.equal(await page.locator("#detail-link").getAttribute("href"), null);
    assert.equal(await page.evaluate(() => window.__xss), undefined);

    // Private snapshot fields never enter the Desk DOM.
    assertNoPrivateText(await page.locator("body").innerText(), fixture, "Archive view text");
    assertNoPrivateText(await page.content(), fixture, "Archive view HTML");

    // Only the real API routes have been used so far.
    const apiPaths = state.requests.filter(entry => entry.path.startsWith("/api/")).map(entry => entry.path);
    assert.deepEqual(apiPaths.slice(0, 2), ["/api/issue", "/api/search"]);
    assert.equal(state.requests.find(entry => entry.path === "/api/issue").method, "GET");
    const firstSearch = state.requests.find(entry => entry.path === "/api/search");
    assert.equal(firstSearch.method, "POST");
    assert.deepEqual(firstSearch.body, {query: "", topic: "", source: "", days: 0, offset: 0});
    assert.equal(state.requests.filter(entry => entry.path === "/api/search").length, 1);

    // Saved view shows bookmarks, coverage and archived publisher names only.
    await page.locator("#tab-saved").click();
    await waitForText(page, "#view-title", "Saved");
    await waitForLoaded(page, 2);
    assert.equal(await page.locator("#tab-saved").getAttribute("aria-current"), "page");
    assert.equal(await page.locator("#tab-archive").getAttribute("aria-current"), null);
    assert.equal(await page.locator("#filters").isVisible(), false);
    assert.equal(await getText(page, "#saved-count"), "2");
    assert.equal(await getText(page, "#list-status"), "2 saved");
    const savedCards = page.locator("#stories .card");
    assert.equal(await savedCards.nth(0).getAttribute("data-id"), fixture.savedIds[0]);
    assert.equal(await savedCards.nth(1).getAttribute("data-id"), fixture.savedIds[1]);
    assert.equal(await savedCards.nth(0).locator(".bookmark").textContent(), "Saved");
    assert.equal(await savedCards.nth(0).locator(".bookmark").getAttribute("aria-pressed"), "true");
    assert.equal(await savedCards.nth(1).locator(".card-source").textContent(), "The New York Times");
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[1].title);
    assert.equal(await page.locator("#detail-coverage").isVisible(), true);
    const coverageLink = page.locator("#detail-coverage-list a");
    assert.equal(await coverageLink.count(), 1);
    assert.equal(await coverageLink.getAttribute("href"), fixture.archive[1].coverage[0].url);
    assert.equal(await coverageLink.getAttribute("rel"), "noopener noreferrer");
    assert.equal(await coverageLink.textContent(), "DW · " + fixture.archive[1].coverage[0].title);
    assertNoPrivateText(await page.locator("body").innerText(), fixture, "Saved view text");

    // Unsave from Saved: removes the card, updates counts and keeps focus usable.
    const savedFirstId = fixture.savedIds[0];
    await savedCards.nth(0).locator(".bookmark").click();
    await waitForLoaded(page, 1);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "unsave", id: savedFirstId});
    assert.equal(await getText(page, "#saved-count"), "1");
    assert.equal(await getText(page, "#list-status"), "1 saved");
    assert.equal(await page.locator("#stories .card").first().getAttribute("data-id"), fixture.savedIds[1]);
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[4].title);
    const afterUnsave = await page.evaluate(() => ({
      cls: document.activeElement.className,
      id: document.activeElement.closest(".card")?.dataset.id || "",
    }));
    assert.ok(afterUnsave.cls.includes("card-select") && afterUnsave.id === fixture.savedIds[1],
      `Focus should move to the remaining story after unsaving: ${JSON.stringify(afterUnsave)}`);

    // Back to Archive reuses the loaded page; the bookmark state is current.
    await page.locator("#tab-archive").click();
    await waitForText(page, "#view-title", "Archive");
    await waitForLoaded(page, 20);
    assert.equal(state.requests.filter(entry => entry.path === "/api/search").length, 1,
      "Returning to an unchanged Archive view should not refetch");
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[4].title,
      "The selected story should stay selected when it exists in the new view");
    const targetCard = page.locator(`#stories .card[data-id="${savedFirstId}"]`);
    assert.equal(await targetCard.locator(".bookmark").textContent(), "Save");
    assert.equal(await targetCard.locator(".bookmark").getAttribute("aria-pressed"), "false");
    await targetCard.locator(".bookmark").click();
    await waitForText(page, `#stories .card[data-id="${savedFirstId}"] .bookmark`, "Saved");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "save", id: savedFirstId});
    assert.equal(await getText(page, "#saved-count"), "2");
    assert.equal(await targetCard.locator(".bookmark").getAttribute("aria-pressed"), "true");
    assert.equal(await getText(page, "#notice"), "Saved for later.");
    assert.equal(await page.locator("#notice").isVisible(), true);
    const afterBookmark = await page.evaluate(() => ({
      cls: document.activeElement.className,
      id: document.activeElement.closest(".card")?.dataset.id || "",
    }));
    assert.ok(afterBookmark.cls.includes("bookmark") && afterBookmark.id === savedFirstId,
      `Bookmark focus should stay on the toggled card: ${JSON.stringify(afterBookmark)}`);

    // Selecting a story updates the reading pane without any network request.
    const fourthId = fixture.archive[3].id;
    const fourthCard = page.locator(`#stories .card[data-id="${fourthId}"]`);
    await fourthCard.locator(".card-select").click();
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[3].title);
    assert.equal(await fourthCard.locator(".card-select").getAttribute("aria-current"), "true");
    assert.equal(await targetCard.locator(".card-select").getAttribute("aria-current"), null);
    assert.equal(state.requests.filter(entry => entry.path === "/api/search").length, 1,
      "Selecting a story must not trigger a search request");

    // Detail bookmark toggles save and unsave through POST /api/action.
    await page.locator("#detail-save").click();
    await waitForText(page, "#detail-save", "Saved");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "save", id: fourthId});
    assert.equal(await getText(page, "#saved-count"), "3");
    assert.equal(await fourthCard.locator(".bookmark").textContent(), "Saved");
    assert.equal(await fourthCard.locator(".bookmark").getAttribute("aria-pressed"), "true");
    await page.locator("#detail-save").click();
    await waitForText(page, "#detail-save", "Save");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "unsave", id: fourthId});
    assert.equal(await getText(page, "#saved-count"), "2");
    assert.equal(await fourthCard.locator(".bookmark").textContent(), "Save");

    // Mark read / unread from the reading pane.
    const secondId = fixture.archive[1].id;
    const secondCard = page.locator(`#stories .card[data-id="${secondId}"]`);
    await secondCard.locator(".card-select").click();
    await waitForText(page, "#detail-heading", fixture.archive[1].title);
    assert.equal(await getText(page, "#detail-read"), "Mark read");
    assert.equal(await secondCard.locator(".card-flag").isVisible(), false);
    await page.locator("#detail-read").click();
    await waitForText(page, "#detail-read", "Mark unread");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "read", id: secondId});
    assert.equal(await secondCard.locator(".card-flag").isVisible(), true);
    assert.ok((await secondCard.getAttribute("class")).includes("is-read"));
    await page.locator("#detail-read").click();
    await waitForText(page, "#detail-read", "Mark read");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "unread", id: secondId});
    assert.equal(await secondCard.locator(".card-flag").isVisible(), false);

    // Archive filters become POST /api/search parameters (topic, source, days).
    await page.selectOption("#filter-topic", "science");
    await waitForLoaded(page, 2);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "", topic: "science", source: "", days: 0, offset: 0});
    assert.equal(await page.locator("#stories .card").first().getAttribute("data-id"), fixture.archive[1].id);
    assert.equal(await page.locator("#stories .card").nth(1).getAttribute("data-id"), fixture.archive[2].id);
    assert.equal(await page.locator("#clear-filters").isVisible(), true);
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[1].title);
    await page.selectOption("#filter-source", "quanta");
    await waitForLoaded(page, 1);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "", topic: "science", source: "quanta", days: 0, offset: 0});
    assert.equal(await page.locator("#stories .card").first().getAttribute("data-id"), fixture.archive[1].id);
    await page.selectOption("#filter-days", "7");
    await waitForLoaded(page, 1);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "", topic: "science", source: "quanta", days: 7, offset: 0});
    await page.locator("#clear-filters").click();
    await waitForLoaded(page, 20);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "", topic: "", source: "", days: 0, offset: 0});
    assert.equal(await page.locator("#filter-topic").inputValue(), "");
    assert.equal(await page.locator("#filter-source").inputValue(), "");
    assert.equal(await page.locator("#filter-days").inputValue(), "0");
    assert.equal(await page.locator("#clear-filters").isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains("card-select")), true,
      "Clearing filters should move focus to the first story");

    // Keyboard: 3 opens Search and focuses the query field.
    await page.keyboard.press("3");
    await waitForLoaded(page, 20);
    assert.equal(await getText(page, "#view-title"), "Search");
    assert.equal(await page.locator("#tab-search").getAttribute("aria-current"), "page");
    assert.equal(await page.locator("#query-field").isVisible(), true);
    assert.equal(await page.locator("#apply-filters").isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.id), "query");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "", topic: "", source: "", days: 0, offset: 0});

    // Shortcuts stay out of the way while typing in the query field.
    await page.keyboard.type("climate");
    await page.keyboard.press("1");
    assert.equal(await getText(page, "#view-title"), "Search");
    assert.equal(await page.locator("#query").inputValue(), "climate1");
    assert.equal(await page.locator("#clear-filters").isVisible(), true);
    await page.keyboard.press("Backspace");
    assert.equal(await page.locator("#query").inputValue(), "climate");
    const searchCountBefore = state.requests.filter(entry => entry.path === "/api/search").length;
    await page.keyboard.press("Enter");
    await waitForText(page, "#state-title", "Searching the archive");
    assert.equal(await page.locator("#state").isVisible(), true);
    assert.equal(await page.locator("#main").getAttribute("aria-busy"), "true");
    assert.equal(await page.locator("#stories .card").count(), 0);
    await waitForLoaded(page, 20);
    assert.equal(state.requests.filter(entry => entry.path === "/api/search").length, searchCountBefore + 1);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "climate", topic: "", source: "", days: 0, offset: 0});
    assert.equal(await getText(page, "#list-status"), "20 results shown");
    assert.equal(await page.locator("#more").isVisible(), true);

    const expectedClimate = app.search({query: "climate", topic: "", source: "", days: 0, offset: 0}).results;
    assert.equal(expectedClimate.length, 20);
    const firstClimate = page.locator("#stories .card").first();
    assert.equal(await firstClimate.getAttribute("data-id"), expectedClimate[0].id);
    await firstClimate.locator(".card-select").click();
    assert.equal(await page.locator("#detail-heading").textContent(), expectedClimate[0].title);
    await page.keyboard.press("j");
    assert.equal(await page.locator("#detail-heading").textContent(), expectedClimate[1].title);
    assert.equal(await page.evaluate(() => document.activeElement.closest(".card")?.dataset.id || ""),
      expectedClimate[1].id);
    await page.keyboard.press("k");
    assert.equal(await page.locator("#detail-heading").textContent(), expectedClimate[0].title);
    assert.equal(await firstClimate.locator(".bookmark").textContent(), "Save");
    await page.keyboard.press("s");
    await waitForText(page, `#stories .card[data-id="${expectedClimate[0].id}"] .bookmark`, "Saved");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "save", id: expectedClimate[0].id});
    assert.equal(await getText(page, "#saved-count"), "3");
    await page.keyboard.press("s");
    await waitForText(page, `#stories .card[data-id="${expectedClimate[0].id}"] .bookmark`, "Save");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/action").pop().body,
      {action: "unsave", id: expectedClimate[0].id});
    assert.equal(await getText(page, "#saved-count"), "2");

    // Next page appends another page of search results.
    await page.locator("#more").click();
    await waitForLoaded(page, 23);
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "climate", topic: "", source: "", days: 0, offset: 20});
    assert.equal(await page.locator("#more").isVisible(), false);
    assert.equal(await getText(page, "#list-status"), "23 results");
    const expectedPage2 = app.search({query: "climate", topic: "", source: "", days: 0, offset: 20}).results;
    assert.equal(expectedPage2.length, 3);
    for (let index = 0; index < expectedPage2.length; index += 1) {
      assert.equal(await page.locator("#stories .card").nth(20 + index).getAttribute("data-id"),
        expectedPage2[index].id);
    }
    assert.equal(await page.locator("#detail-heading").textContent(), expectedClimate[0].title,
      "Loading another page should keep the selected story");

    // Slash focuses the query field without typing into it.
    await page.evaluate(() => document.getElementById("view-title").focus());
    await page.keyboard.press("/");
    assert.equal(await getText(page, "#view-title"), "Search");
    assert.equal(await page.evaluate(() => document.activeElement.id), "query");
    assert.equal(await page.locator("#query").inputValue(), "climate");

    // No-result search shows a recoverable empty state.
    await page.locator("#query").fill("zzzz-nothing");
    assert.equal(await page.locator("#clear-filters").isVisible(), true);
    await page.locator("#search-submit").click();
    await waitForState(page, "No stories match your search");
    assert.equal(await page.locator("#stories .card").count(), 0);
    assert.equal(await getText(page, "#state-action"), "Clear filters");
    assert.equal(await page.locator("#more").isVisible(), false);
    assert.equal(await getText(page, "#list-status"), "");
    assert.deepEqual(state.requests.filter(entry => entry.path === "/api/search").pop().body,
      {query: "zzzz-nothing", topic: "", source: "", days: 0, offset: 0});
    await page.locator("#state-action").click();
    await waitForLoaded(page, 20);
    assert.equal(await page.locator("#query").inputValue(), "");
    assert.equal(await page.locator("#clear-filters").isVisible(), false);
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[0].title);
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains("card-select")), true);

    // Number shortcuts switch views and focus the heading; slash works from Archive.
    await page.keyboard.press("1");
    assert.equal(await getText(page, "#view-title"), "Archive");
    assert.equal(await page.evaluate(() => document.activeElement.id), "view-title");
    await waitForLoaded(page, 20);
    await page.keyboard.press("/");
    await waitForLoaded(page, 20);
    assert.equal(await getText(page, "#view-title"), "Search");
    assert.equal(await page.evaluate(() => document.activeElement.id), "query");
    await page.evaluate(() => document.getElementById("view-title").focus());
    await page.keyboard.press("2");
    assert.equal(await getText(page, "#view-title"), "Saved");
    assert.equal(await page.evaluate(() => document.activeElement.id), "view-title");
    assert.equal(await page.locator("#filters").isVisible(), false);
    assert.equal(await page.locator("#stories .card").count(), 2);
    await page.keyboard.press("1");
    assert.equal(await getText(page, "#view-title"), "Archive");
    await page.locator("#stories .card").first().locator(".card-select").click();
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[0].title);

    // Dark and light palettes meet contrast targets.
    await page.emulateMedia({media: "screen", colorScheme: "light"});
    const light = await themeColors(page);
    assert.equal(light.darkScheme, false);
    assert.match(light.colorScheme, /light/);
    assert.ok(light.bgLuminance > 0.75, `Light background should be light: ${light.background}`);
    for (const [name, value] of Object.entries(light.contrasts)) {
      assert.ok(value >= 4.5, `Light ${name} contrast ${value} < 4.5`);
    }
    await runAxe(page, "desk desktop archive light");
    screenshots.push(path.join(outputRoot, "desk-desktop-light.png"));
    await page.screenshot({path: screenshots[screenshots.length - 1]});

    await page.emulateMedia({media: "screen", colorScheme: "dark"});
    const dark = await themeColors(page);
    assert.equal(dark.darkScheme, true);
    assert.match(dark.colorScheme, /dark/);
    assert.notEqual(dark.background, light.background);
    assert.notEqual(dark.colors.color, light.colors.color);
    assert.ok(dark.bgLuminance < 0.2, `Dark background should be dark: ${dark.background}`);
    for (const [name, value] of Object.entries(dark.contrasts)) {
      assert.ok(value >= 4.5, `Dark ${name} contrast ${value} < 4.5`);
    }
    await runAxe(page, "desk desktop archive dark");
    screenshots.push(path.join(outputRoot, "desk-desktop-dark.png"));
    await page.screenshot({path: screenshots[screenshots.length - 1]});
    await page.emulateMedia({media: "screen", colorScheme: "light"});
    summary.themes = {light, dark};

    // Whole-run guards.
    assert.deepEqual(pageErrors, [], `Desktop page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(consoleErrors, [], `Desktop console errors: ${consoleErrors.join("; ")}`);
    assert.deepEqual(external, [], `Desktop external requests: ${external.join(", ")}`);
    assert.deepEqual(await page.evaluate(() => window.__cspViolations), [],
      "Strict CSP should not report violations on the Desk");
    assertNoPrivateText(await page.locator("body").innerText(), fixture, "Final desktop text");
    const allowed = new Set(["/desk", "/desk.js", "/desk.css", "/", "/favicon.ico",
      "/api/issue", "/api/search", "/api/action"]);
    const paths = [...new Set(state.requests.map(entry => entry.path))].sort();
    for (const route of paths) assert.ok(allowed.has(route), `Desk requested an unexpected route: ${route}`);
    for (const entry of state.requests.filter(item => item.path === "/api/action")) {
      assert.ok(["save", "unsave", "read", "unread"].includes(entry.body.action),
        `Desk sent an unexpected action: ${entry.body.action}`);
    }
    summary.routes = paths;
    summary.requests = state.requests.length;
    summary.savedCount = fixture.snapshot.saved.length;
    summary.cspViolations = 0;
    summary.externalRequests = 0;
    return summary;
  } finally {
    await context.close();
    await app.close();
  }
}

/* ---------- Mobile / responsive flow ---------- */

async function runMobileFlow(browser, outputRoot, screenshots) {
  const app = await startMockServer();
  const {state, fixture} = app;
  const io = await newContext(browser, app.origin, {
    viewport: {width: 390, height: 844}, colorScheme: "light", mobile: true,
  });
  const {context, page, external, pageErrors, consoleErrors} = io;
  const summary = {widths: {}};
  try {
    await page.goto(app.origin + "/desk", {waitUntil: "domcontentloaded"});
    await waitForLoaded(page, 20);
    assert.equal(await page.locator("#detail").isVisible(), false,
      "Narrow screens should start with the list only and no reading pane");
    assert.equal(await page.locator("#workspace").getAttribute("data-selection"), "none");

    for (const width of [320, 390, 768]) {
      await page.setViewportSize({width, height: 900});
      await page.waitForFunction(want => document.documentElement.clientWidth === want, width);
      const layout = await measureLayout(page);
      assert.equal(await page.locator("#detail").isVisible(), false, `${width}px: reading pane should be closed`);
      assertMobileLayout(layout, width, `desk ${width}px`);
      const listWidth = await page.locator(".list-pane").evaluate(node => node.getBoundingClientRect().width);
      assert.ok(listWidth >= width - 80, `${width}px: list pane should fill the single column (${listWidth})`);
      summary.widths[width] = {
        clientWidth: layout.clientWidth,
        scrollWidth: layout.scrollWidth,
        listWidth,
        targets: layout.targets.length,
        minTargetHeight: Math.min(...layout.targets.map(target => target.height)),
        minTargetWidth: Math.min(...layout.targets.map(target => target.width)),
        bodyFont: layout.bodyFont,
        h1Font: layout.h1Font,
      };
    }

    // Tapping a headline opens the reading pane above the list.
    await page.setViewportSize({width: 390, height: 844});
    await page.waitForFunction(() => document.documentElement.clientWidth === 390);
    await page.locator("#stories .card").first().locator(".card-select").tap();
    await page.waitForFunction(() => document.getElementById("workspace").dataset.selection === "story");
    assert.equal(await page.locator("#detail").isVisible(), true);
    assert.equal(await page.locator("#detail-close").isVisible(), true);
    assert.equal(await page.locator("#detail-heading").textContent(), fixture.archive[0].title);
    const order = await page.evaluate(() => {
      const detail = document.getElementById("detail").getBoundingClientRect();
      const list = document.querySelector(".list-pane").getBoundingClientRect();
      return {detailTop: detail.top, listTop: list.top};
    });
    assert.ok(order.detailTop < order.listTop, `Mobile reading pane should sit above the list: ${JSON.stringify(order)}`);
    const openLayout = await measureLayout(page);
    assertMobileLayout(openLayout, 390, "desk 390px with reading pane");
    await runAxe(page, "desk mobile 390 reading pane");
    screenshots.push(path.join(outputRoot, "desk-mobile-390.png"));
    await page.screenshot({path: screenshots[screenshots.length - 1]});

    // Back to list closes the pane and returns focus to the story.
    await page.locator("#detail-close").tap();
    await page.waitForFunction(() => document.getElementById("workspace").dataset.selection === "none");
    assert.equal(await page.locator("#detail").isVisible(), false);
    const afterClose = await page.evaluate(() => ({
      cls: document.activeElement.className,
      id: document.activeElement.closest(".card")?.dataset.id || "",
    }));
    assert.ok(afterClose.cls.includes("card-select") && afterClose.id === fixture.archive[0].id,
      `Closing the pane should return focus to the story: ${JSON.stringify(afterClose)}`);

    // Escape closes the mobile reading pane as well.
    await page.locator("#stories .card").first().locator(".card-select").tap();
    await page.waitForFunction(() => document.getElementById("workspace").dataset.selection === "story");
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => document.getElementById("workspace").dataset.selection === "none");
    assert.equal(await page.locator("#detail").isVisible(), false);

    // 200% text reflows at 320px with no horizontal overflow, pane open or closed.
    await page.setViewportSize({width: 320, height: 900});
    await page.waitForFunction(() => document.documentElement.clientWidth === 320);
    const before = await measureLayout(page);
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    await page.waitForFunction(() => parseFloat(getComputedStyle(document.body).fontSize) >= 31.5);
    const scaled = await measureLayout(page);
    assert.ok(scaled.bodyFont >= 31.5, `Body text at 200% should be at least 32px (${scaled.bodyFont}px)`);
    assert.ok(scaled.h1Font > before.h1Font, `Heading should grow with 200% text (${before.h1Font}px -> ${scaled.h1Font}px)`);
    assertMobileLayout(scaled, 320, "desk 320px at 200% text");
    await page.locator("#stories .card").first().locator(".card-select").tap();
    await page.waitForFunction(() => document.getElementById("workspace").dataset.selection === "story");
    const scaledOpen = await measureLayout(page);
    assertMobileLayout(scaledOpen, 320, "desk 320px at 200% text with reading pane");
    await page.locator("#detail-close").tap();
    await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
    summary.fontScaling = {
      bodyFont: scaled.bodyFont,
      h1FontBefore: before.h1Font,
      h1FontAfter: scaled.h1Font,
      openScrollWidth: scaledOpen.scrollWidth,
      openClientWidth: scaledOpen.clientWidth,
    };

    // Mobile keyboard shortcut: 3 opens Search and focuses the query field.
    await page.setViewportSize({width: 390, height: 844});
    await page.waitForFunction(() => document.documentElement.clientWidth === 390);
    await page.evaluate(() => document.getElementById("view-title").focus());
    await page.keyboard.press("3");
    await waitForLoaded(page, 20);
    assert.equal(await getText(page, "#view-title"), "Search");
    assert.equal(await page.evaluate(() => document.activeElement.id), "query");

    assert.deepEqual(pageErrors, [], `Mobile page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(consoleErrors, [], `Mobile console errors: ${consoleErrors.join("; ")}`);
    assert.deepEqual(external, [], `Mobile external requests: ${external.join(", ")}`);
    assert.deepEqual(await page.evaluate(() => window.__cspViolations), [],
      "Strict CSP should not report violations on mobile");
    summary.apiPaths = [...new Set(state.requests.filter(entry => entry.path.startsWith("/api/")).map(entry => entry.path))].sort();
    return summary;
  } finally {
    await context.close();
    await app.close();
  }
}

/* ---------- Error and empty-state flow ---------- */

async function runErrorAndEmptyFlow(browser, outputRoot, screenshots) {
  const app = await startMockServer();
  const {state, fixture} = app;
  state.failIssue = true;
  const io = await newContext(browser, app.origin, {viewport: {width: 1280, height: 900}, colorScheme: "light"});
  const {context, page, external, pageErrors, consoleErrors} = io;
  const summary = {};
  try {
    await page.goto(app.origin + "/desk", {waitUntil: "domcontentloaded"});
    await waitForState(page, "The Desk is offline");
    assert.equal(await page.locator("#state").getAttribute("role"), "alert");
    assert.equal(await page.locator("#tab-archive").isEnabled(), false);
    assert.equal(await page.locator("#stories .card").count(), 0);
    assert.equal(await getText(page, "#state-action"), "Try again");
    const errorText = await getText(page, "#state-description");
    assert.match(errorText, /local service/i);
    for (const forbidden of ["127.0.0.1", "http://", "https://", "localhost"]) {
      assert.ok(!errorText.includes(forbidden), `Offline message should not expose connection info: ${errorText}`);
    }
    await runAxe(page, "desk desktop offline error");
    screenshots.push(path.join(outputRoot, "desk-error.png"));
    await page.screenshot({path: screenshots[screenshots.length - 1]});

    // Retry after the service recovers.
    state.failIssue = false;
    await page.locator("#state-action").click();
    await waitForLoaded(page, 20);
    assert.equal(await page.locator("#state").isVisible(), false);
    assert.equal(await getText(page, "#view-title"), "Archive");
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains("card-select")), true,
      "Retry should focus the first loaded story");

    // A failed search shows an alert-style error state with retry.
    state.failNextSearch = 1;
    await page.locator("#tab-search").click();
    await waitForState(page, "Search is unavailable");
    assert.equal(await page.locator("#state").getAttribute("role"), "alert");
    assert.match(await getText(page, "#state-description"), /couldn't read or write its local data/i);
    assert.equal(await getText(page, "#state-action"), "Try again");
    assert.equal(await page.locator("#tab-search").isEnabled(), true);
    await page.locator("#state-action").click();
    await waitForLoaded(page, 20);
    assert.equal(await page.locator("#state").isVisible(), false);
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains("card-select")), true,
      "Retry after a failed search should focus the first result");

    // A failed next page keeps loaded results and reports the problem in the notice.
    state.failNextSearch = 1;
    await page.locator("#more").click();
    await page.locator("#notice").waitFor({state: "visible"});
    assert.match(await getText(page, "#notice"), /couldn't read or write its local data/i);
    assert.ok((await page.locator("#notice").getAttribute("class")).includes("is-error"));
    assert.equal(await page.locator("#stories .card").count(), 20, "Failed next page should keep loaded results");
    assert.equal(await page.locator("#more").isEnabled(), true);
    await page.locator("#more").click();
    await waitForLoaded(page, 28);
    assert.equal(await page.locator("#more").isVisible(), false);
    assert.equal(await page.locator("#notice").isVisible(), false,
      "A successful retry should clear the old error notice");

    // Empty catalog: Archive, Saved and Search empty states.
    state.empty = true;
    state.snapshot.saved = [];
    state.snapshot.opened = [];
    state.snapshot.issue = [];
    await page.reload({waitUntil: "domcontentloaded"});
    await waitForState(page, "The archive is empty");
    assert.equal(await page.locator("#stories .card").count(), 0);
    assert.equal(await page.locator("#state-action").isVisible(), false);
    assert.equal(await getText(page, "#saved-count"), "");
    assert.equal(await page.locator("#more").isVisible(), false);
    await runAxe(page, "desk desktop empty archive");

    await page.locator("#tab-saved").click();
    await waitForState(page, "Nothing saved yet");
    assert.equal(await getText(page, "#state-action"), "Browse the archive");
    assert.equal(await page.locator("#filters").isVisible(), false);
    await page.locator("#state-action").click();
    await waitForState(page, "The archive is empty");
    assert.equal(await getText(page, "#view-title"), "Archive");
    assert.equal(await page.evaluate(() => document.activeElement.id), "view-title");

    await page.locator("#tab-search").click();
    await waitForState(page, "The archive is empty");
    assert.equal(await getText(page, "#view-title"), "Search");
    await page.locator("#query").fill("water");
    assert.equal(await page.locator("#clear-filters").isVisible(), true);
    await page.locator("#search-submit").click();
    await waitForState(page, "No stories match your search");
    assert.equal(await getText(page, "#state-action"), "Clear filters");
    assert.equal(await page.locator("#more").isVisible(), false);
    assert.equal(await getText(page, "#list-status"), "");
    await page.locator("#state-action").click();
    await waitForState(page, "The archive is empty");
    assert.equal(await page.locator("#query").inputValue(), "");
    assert.equal(await page.locator("#clear-filters").isVisible(), false);

    assert.deepEqual(pageErrors, [], `Error-flow page errors: ${pageErrors.join("; ")}`);
    const unexpectedConsole = consoleErrors.filter(message =>
      !/net::ERR_/i.test(message) && !/status of 50[0-9]/i.test(message));
    assert.deepEqual(unexpectedConsole, [], `Unexpected error-flow console messages: ${unexpectedConsole.join("; ")}`);
    assert.deepEqual(external, [], `Error-flow external requests: ${external.join(", ")}`);
    assert.deepEqual(await page.evaluate(() => window.__cspViolations), [],
      "Strict CSP should not report violations in error and empty states");
    assertNoPrivateText(await page.locator("body").innerText(), fixture, "Error-flow text");
    summary.apiPaths = [...new Set(state.requests.filter(entry => entry.path.startsWith("/api/")).map(entry => entry.path))].sort();
    summary.recordedConsole = consoleErrors.length;
    return summary;
  } finally {
    await context.close();
    await app.close();
  }
}

/* ---------- Main ---------- */

(async () => {
  const outputRoot = path.resolve(process.env.PATCHCUE_TASK_OUTPUT || os.tmpdir());
  fs.mkdirSync(outputRoot, {recursive: true});
  const screenshots = [];
  assertStatic();
  console.log("Static guards passed: desk.htm, desk.js and desk.css are self-contained and use only /api/issue, /api/search and /api/action.");
  let browser = null;
  try {
    browser = await chromium.launch({
      headless: true,
      args: ["--disable-background-networking", "--disable-component-update", "--no-first-run"],
    });
    const desktop = await runDesktopFlow(browser, outputRoot, screenshots);
    console.log("Desktop flow passed: split view, bookmarks, filters, search, pagination, keyboard, themes and CSP.");
    const mobile = await runMobileFlow(browser, outputRoot, screenshots);
    console.log("Mobile flow passed: 320/390/768px layouts, 44px targets, reading pane, 200% text and Escape.");
    const errors = await runErrorAndEmptyFlow(browser, outputRoot, screenshots);
    console.log("Error and empty flows passed: offline retry, search retry, paging notice, empty Archive/Saved/Search.");
    const resultPath = path.join(outputRoot, "desk-result.json");
    fs.writeFileSync(resultPath, JSON.stringify({
      viewports: {desktop: [1440, 960], mobile: [320, 390, 768]},
      desktop, mobile, errors,
      axe: axeReport,
      screenshots,
      allowedRoutes: ["/desk", "/desk.js", "/desk.css", "/api/issue", "/api/search", "/api/action"],
    }, null, 2));
    console.log("Axe checks:", axeReport.scans.map(scan => `${scan.label}=${scan.status}`).join(", "));
    console.log("Result", resultPath);
  } finally {
    if (browser) await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
