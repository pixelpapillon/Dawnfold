// Variant phone-reader check for the production "Download offline summaries"
// flow. Starts a disposable PatchCue service on 127.0.0.1 with a fresh
// loopback port and a synthetic SQLite fixture, serves the real panel files,
// clicks the actual #export-edition button on /desktop, inspects the saved
// bytes, then opens the downloaded HTML offline (file://) in Chromium phone
// contexts at 280/364/430 CSS px. Never point this at a real install, port
// 8765, or real user data.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const {spawn, spawnSync} = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {randomUUID} = require("node:crypto");
const {TextDecoder} = require("node:util");

const REPO_ROOT = path.resolve(__dirname, "..");
const PANEL_DIR = path.join(REPO_ROOT, "patchcue", "panel");
const WIDTHS = [280, 364, 430];
const SCALED_WIDTHS = WIDTHS;
const MIN_TAP = 44;
const SEED_SCRIPT = `
import sys
import time
from pathlib import Path

from patchcue.sidebar import DEFAULTS, Newsroom

db, project_dir, token, memo, label, saved_title, private_keyword = (
    Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5],
    sys.argv[6], sys.argv[7])
now = int(time.time())
room = Newsroom(db)
folder = Path(project_dir)
folder.mkdir(parents=True, exist_ok=True)
connection_id = "a" * 32
project_id = "b" * 24
connections = [{
    "id": connection_id, "project": project_id, "host": "codex",
    "root": str(folder.resolve()), "label": label,
}]
long_token = "Unbroken" + "X" * 96 + token
long_headline = "Orbital telescope detects a " + long_token + " signal over the southern ridge"
long_summary = ("Synthetic publisher summary with a long unbroken token " + "Y" * 120 + token
                + " followed by ordinary words so the paragraph wraps across several lines.")
headlines = [
    long_headline,
    "Regional rail strike enters second week " + token,
    "Museum restores bronze age shipwreck " + token,
    "Coral survey maps warmer reef currents " + token,
    "Quantum lab reports stable qubit pulse " + token,
    "Mountain clinic opens winter care ward " + token,
    "Harbor ferry timetable expands for summer " + token,
]
stories = []
for index, headline in enumerate(headlines):
    stories.append({
        "id": "%024x" % (index + 1),
        "title": headline,
        "summary": (long_summary if index == 2
                    else "Synthetic publisher summary %d for %s." % (index + 1, token)),
        "at": now - 60 * (index + 1),
        "url": "https://example.invalid/story-%d?ref=%s" % (index + 1, token),
        "source": "bbc",
        "topics": ["science"],
        "kind": "video" if index == 1 else "article",
    })
# A second publisher with the same long headline becomes the related-coverage link.
stories.append({
    "id": "%024x" % 9,
    "title": long_headline,
    "summary": "Synthetic coverage summary " + token,
    "at": now - 61,
    "url": "https://example.invalid/coverage-1?ref=" + token + "&long=" + "Z" * 80,
    "source": "dw",
    "topics": ["science"],
    "kind": "article",
})
# This culture story comes from recurring conversation summaries so its live
# reason mentions conversations; that reason must stay out of the export.
stories.append({
    "id": "%024x" % 10,
    "title": "Community gardens expand across the river district " + token,
    "summary": "Synthetic culture summary " + token + ".",
    "at": now - 30,
    "url": "https://example.invalid/culture-1?ref=" + token,
    "source": "bbc",
    "topics": ["culture"],
    "kind": "article",
})
old = {
    "id": "f" * 24,
    "title": saved_title,
    "summary": "Synthetic saved-only summary " + token,
    "at": now - 9 * 86400,
    "url": "https://example.invalid/saved-only?ref=" + token,
    "source": "bbc",
    "topics": ["science"],
    "kind": "article",
}
today = room.snapshot()["day"]
summaries = {connection_id: {"days": {
    str(now // 86400 - 14): {"at": now - 14 * 86400 + 30, "topics": ["science", "culture"],
                             "directions": ["Research and writing"]},
    str(now // 86400 - 7): {"at": now - 7 * 86400 + 30, "topics": ["science", "culture"],
                            "directions": ["Interface design"]},
    str(now // 86400): {"at": now - 30, "topics": ["science", "culture"],
                        "directions": ["Testing and delivery"]},
}, "completion": 0}}
room.write(
    prefs=dict(DEFAULTS, topics=["science"], explore=0, sources=["bbc"], keywords=[private_keyword]),
    cache={"bbc": {"status": "ok", "at": now, "retryAt": now + 3600, "stories": stories}},
    checked=today,
    checked_sources=["bbc"],
    updated=now,
    note=memo,
    connections=connections,
    activity_summaries=summaries,
    activity_personalize=True,
    saved={old["id"]: dict(old, savedAt=now)},
)
`;

let axeSource = null;
try {
  axeSource = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
} catch {
  axeSource = null;
}
const axeReport = {installed: Boolean(axeSource), scans: []};

function pythonCandidates() {
  const configured = (process.env.PATCHCUE_TEST_PYTHON || "").trim().replace(/^"|"$/g, "");
  if (configured) {
    if (fs.existsSync(configured)) return [{command: configured, prefix: []}];
    const parts = configured.split(/\s+/).filter(Boolean);
    if (parts.length > 1) return [{command: parts[0], prefix: parts.slice(1)}];
    return [{command: configured, prefix: []}];
  }
  const candidates = [];
  if (process.platform === "win32") {
    // The py launcher picks the newest Python 3 when several are installed.
    candidates.push({command: "py", prefix: ["-3"]});
    const roots = [
      process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, "Programs", "Python") : "",
      process.env.ProgramFiles ? path.join(process.env.ProgramFiles, "Python") : "",
    ].filter(Boolean);
    for (const root of roots) {
      let entries = [];
      try {
        entries = fs.readdirSync(root)
          .filter(name => /^Python3\d+(?:-\d+)?$/.test(name))
          .sort((a, b) => Number(b.slice(7).split("-")[0]) - Number(a.slice(7).split("-")[0]));
      } catch {
        continue;
      }
      for (const name of entries) {
        const executable = path.join(root, name, "python.exe");
        if (fs.existsSync(executable)) candidates.push({command: executable, prefix: []});
      }
    }
    candidates.push({command: "python3", prefix: []}, {command: "python", prefix: []});
  } else {
    candidates.push(
      {command: "python3", prefix: []},
      {command: "python3.13", prefix: []},
      {command: "python3.12", prefix: []},
      {command: "python3.11", prefix: []},
      {command: "python", prefix: []},
    );
  }
  return candidates;
}

function resolvePython() {
  const tried = [];
  for (const candidate of pythonCandidates()) {
    const probe = spawnSync(
      candidate.command,
      [...candidate.prefix, "-B", "-X", "utf8", "-c",
        "import sys, tomllib; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
      {encoding: "utf8", timeout: 15000, windowsHide: true},
    );
    if (!probe.error && probe.status === 0) return candidate;
    const reason = probe.error
      ? probe.error.message
      : ((probe.stderr || probe.stdout || "").trim().split(/\r?\n/).pop() || "unsupported");
    tried.push(`${[candidate.command, ...candidate.prefix].join(" ")}: ${reason}`);
  }
  throw new Error(
    "PatchCue needs Python 3.11 or newer (the standard-library tomllib module). " +
    "Set PATCHCUE_TEST_PYTHON to a Python 3.11+ executable.\nTried:\n" + tried.join("\n"),
  );
}

function request(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, response => {
      const chunks = [];
      response.on("data", chunk => chunks.push(chunk));
      response.on("end", () => {
        const bytes = Buffer.concat(chunks);
        resolve({
          status: response.statusCode,
          headers: response.headers,
          bytes,
          body: bytes.toString("utf8"),
        });
      });
    });
    req.setTimeout(10000, () => req.destroy(new Error("Request timed out.")));
    req.on("error", reject);
  });
}

function startApp(python, dbPath, env) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      python.command,
      [...python.prefix, "-B", "-X", "utf8", "-m", "patchcue", "sidebar",
        "--port", "0", "--news-db", dbPath],
      {cwd: REPO_ROOT, env, stdio: ["ignore", "pipe", "pipe"], windowsHide: true},
    );
    let settled = false;
    let output = "";
    let errors = "";
    let timer;
    const fail = error => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(error);
    };
    timer = setTimeout(() => {
      child.kill();
      fail(new Error(`PatchCue service did not start in time.\n${output}\n${errors}`));
    }, 30000);
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", chunk => { errors += chunk; });
    child.stdout.on("data", chunk => {
      output += chunk;
      const match = output.match(/http:\/\/127\.0\.0\.1:(\d+)/);
      if (match && !settled) {
        settled = true;
        clearTimeout(timer);
        resolve({child, port: Number(match[1])});
      }
    });
    child.on("error", fail);
    child.on("exit", (code, signal) => {
      fail(new Error(
        `PatchCue service exited before it was ready (${code ?? signal}).\n${output}\n${errors}`,
      ));
    });
  });
}

async function waitHealthy(baseUrl, instance) {
  const deadline = Date.now() + 20000;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const response = await request(baseUrl + "/api/health");
      if (response.status === 200 && JSON.parse(response.body).instance === instance) return;
      lastError = new Error(`Unexpected health response: ${response.status}`);
    } catch (error) {
      lastError = error;
    }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`PatchCue health check failed: ${lastError ? lastError.message : "timeout"}`);
}

function stopApp(child) {
  if (!child || child.exitCode !== null) return Promise.resolve();
  return new Promise(resolve => {
    const timer = setTimeout(() => {
      try { child.kill("SIGKILL"); } catch { /* Process already exited. */ }
    }, 5000);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    try {
      child.kill();
    } catch {
      clearTimeout(timer);
      resolve();
    }
  });
}

const issue = page => page.evaluate(async () => (await fetch("/api/issue")).json());

async function waitReady(page) {
  await page.locator("#settings:enabled").waitFor({timeout: 60000});
  await page.locator("#refresh:enabled").waitFor({timeout: 60000});
  await page.locator("#personal-note").waitFor({state: "visible"});
  await page.locator("#export-edition:enabled").waitFor({timeout: 60000});
}

async function downloadEdition(page, target) {
  const pending = page.waitForEvent("download");
  await page.locator("#export-edition").click();
  const download = await pending;
  const suggested = download.suggestedFilename();
  assert.match(suggested, /^Dawnfold-\d{4}-\d{2}-\d{2}\.html$/);
  await download.saveAs(target);
  return {suggested, bytes: fs.readFileSync(target)};
}

function assertStyleMarkers(css, label) {
  for (const marker of [
    "env(safe-area-inset-top)",
    "env(safe-area-inset-right)",
    "env(safe-area-inset-bottom)",
    "env(safe-area-inset-left)",
    "-webkit-text-size-adjust: 100%",
    "text-size-adjust: 100%",
    "@media (prefers-color-scheme: dark)",
    "@media print",
    "clamp(",
    "min-height: 44px",
    "overflow-wrap:anywhere",
    "overflow-wrap: anywhere",
  ]) {
    assert.ok(css.includes(marker), `${label}: missing embedded CSS marker ${marker}`);
  }
  for (const forbidden of ["@import", "url(", "http://", "https://"]) {
    assert.ok(!css.includes(forbidden), `${label}: embedded CSS contains ${forbidden}`);
  }
  assert.ok(css.length > 1000, `${label}: embedded CSS looks unexpectedly small`);
  assert.ok(css.length < 12000, `${label}: embedded CSS is not lightweight (${css.length} chars)`);
}

function assertPrivateExcluded(html, secrets) {
  for (const secret of secrets) {
    assert.ok(!html.includes(secret), `Export leaked private value: ${secret}`);
  }
  for (const marker of [
    "Why this story", "recent work on", "come up repeatedly", "conversations",
    "Testing and delivery", "Interface design", "Research and writing",
    "127.0.0.1", "localhost", "http://", "PrivateFolder", "PrivateMemo", "PrivateProject",
    "PrivateKeyword", "SavedOnly",
  ]) {
    assert.ok(!html.includes(marker), `Export leaked private or local text: ${marker}`);
  }
}

function assertSelfContained(html) {
  for (const marker of [
    "<script", "<link", "<iframe", "<img", "<form", "<object", "<embed", "<video",
    "<audio", "<source", "<canvas", "@import", "url(", "src=", "srcset=",
    "javascript:", "onerror=", "onload=", "onclick=", "fetch(", "XMLHttpRequest",
    "WebSocket",
  ]) {
    assert.ok(!html.includes(marker), `Export should be one self-contained file: ${marker}`);
  }
}

async function openOffline(browser, fileUrl, width) {
  const context = await browser.newContext({
    viewport: {width, height: 800},
    isMobile: true,
    hasTouch: true,
    deviceScaleFactor: 2,
    offline: true,
    locale: "en-US",
  });
  const requests = [];
  const errors = [];
  const page = await context.newPage();
  page.on("request", req => requests.push(req.url()));
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(fileUrl, {waitUntil: "load"});
  return {context, page, requests, errors};
}

function measure(page) {
  return page.evaluate(() => {
    const root = document.documentElement;
    const overflows = [];
    for (const node of document.body.querySelectorAll("*")) {
      const rect = node.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0 &&
          (rect.right > window.innerWidth + 0.5 || rect.left < -0.5)) {
        overflows.push(`${node.tagName}:${(node.textContent || "").trim().slice(0, 32)}`);
      }
    }
    const bodyRect = document.body.getBoundingClientRect();
    const links = [...document.querySelectorAll("a")].map(link => {
      const rect = link.getBoundingClientRect();
      return {
        text: (link.textContent || "").trim().slice(0, 40),
        width: rect.width,
        height: rect.height,
        scrollHeight: link.scrollHeight,
        clientHeight: link.clientHeight,
      };
    });
    return {
      innerWidth: window.innerWidth,
      clientWidth: root.clientWidth,
      scrollWidth: root.scrollWidth,
      bodyScrollWidth: document.body.scrollWidth,
      bodyLeft: bodyRect.left,
      bodyRight: bodyRect.right,
      overflows,
      links,
      bodyFont: parseFloat(getComputedStyle(document.body).fontSize),
      h1Font: parseFloat(getComputedStyle(document.querySelector("h1")).fontSize),
    };
  });
}

function assertLayout(layout, width, label) {
  assert.equal(layout.clientWidth, width, `${label}: layout viewport should be ${width}px`);
  assert.equal(
    layout.scrollWidth,
    layout.clientWidth,
    `${label}: horizontal overflow ${layout.scrollWidth} > ${layout.clientWidth}`,
  );
  assert.ok(
    layout.bodyScrollWidth <= width,
    `${label}: body is wider than the viewport (${layout.bodyScrollWidth} > ${width})`,
  );
  assert.ok(
    layout.bodyLeft >= -0.5 && layout.bodyRight <= width + 0.5,
    `${label}: body box crosses the viewport edge (${layout.bodyLeft}..${layout.bodyRight})`,
  );
  assert.deepEqual(layout.overflows, [], `${label}: elements cross the viewport edge`);
  assert.deepEqual(
    layout.links.filter(link => link.scrollHeight > link.clientHeight + 1).map(link => link.text),
    [],
    `${label}: article link text is clipped`,
  );
}

function assertTapTargets(layout, label) {
  assert.ok(layout.links.length > 0, `${label}: expected article links`);
  for (const link of layout.links) {
    assert.ok(
      link.height >= MIN_TAP - 0.5,
      `${label}: link "${link.text}" height ${link.height} should be at least ${MIN_TAP}px`,
    );
    assert.ok(
      link.width >= MIN_TAP - 0.5,
      `${label}: link "${link.text}" width ${link.width} should be at least ${MIN_TAP}px`,
    );
  }
}

function minTap(layout) {
  return {
    height: Math.min(...layout.links.map(link => link.height)),
    width: Math.min(...layout.links.map(link => link.width)),
  };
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
    const linkStyle = getComputedStyle(document.querySelector("article a"));
    const metaStyle = getComputedStyle(document.querySelector("article small"));
    return {
      colorScheme: getComputedStyle(document.documentElement).colorScheme || "",
      background: bodyStyle.backgroundColor,
      color: bodyStyle.color,
      link: linkStyle.color,
      meta: metaStyle.color,
      bgLuminance: luminance(bodyStyle.backgroundColor),
      colorLuminance: luminance(bodyStyle.color),
      bodyContrast: contrast(bodyStyle.color, bodyStyle.backgroundColor),
      linkContrast: contrast(linkStyle.color, bodyStyle.backgroundColor),
      metaContrast: contrast(metaStyle.color, bodyStyle.backgroundColor),
      maxWidth: bodyStyle.maxWidth,
      paddingTop: bodyStyle.paddingTop,
      printMedia: matchMedia("print").matches,
      darkScheme: matchMedia("(prefers-color-scheme: dark)").matches,
    };
  });
}

async function assertAxe(page, label) {
  if (!axeSource) {
    console.log(`axe-core not installed; skipped automated accessibility scan for ${label}.`);
    axeReport.scans.push({label, status: "skipped"});
    return;
  }
  await page.evaluate(axeSource);
  const violations = await page.evaluate(async () => {
    const result = await axe.run(document, {
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
    });
    return result.violations.map(item => [
      item.id, item.nodes.map(node => node.target).slice(0, 4),
    ]);
  });
  axeReport.scans.push({label, status: violations.length ? "failed" : "passed", violations});
  assert.deepEqual(violations, [], `Accessibility violations at ${label}`);
}

(async () => {
  const python = resolvePython();
  const outputRoot = path.resolve(process.env.PATCHCUE_TASK_OUTPUT || os.tmpdir());
  fs.mkdirSync(outputRoot, {recursive: true});
  const workspace = fs.mkdtempSync(path.join(outputRoot, "patchcue-mobile-edition-"));
  const dbPath = path.join(workspace, "news.sqlite3");
  const projectDir = path.join(workspace, "PrivateFolder-" + randomUUID().slice(0, 8));
  const profile = path.join(workspace, "profile");
  for (const name of ["local", "roaming", "xdg", "tmp"]) {
    fs.mkdirSync(path.join(profile, name), {recursive: true});
  }
  const token = randomUUID().slice(0, 8);
  const memo = "PrivateMemo-" + randomUUID();
  const projectLabel = "PrivateProject-" + randomUUID().slice(0, 12);
  const savedTitle = "SavedOnly-" + randomUUID();
  const privateKeyword = "PrivateKeyword-" + randomUUID().slice(0, 12);
  const instance = randomUUID();
  const env = {
    ...process.env,
    LOCALAPPDATA: path.join(profile, "local"),
    APPDATA: path.join(profile, "roaming"),
    USERPROFILE: profile,
    HOME: profile,
    XDG_DATA_HOME: path.join(profile, "xdg"),
    TEMP: path.join(profile, "tmp"),
    TMP: path.join(profile, "tmp"),
    PATCHCUE_INSTANCE: instance,
  };
  let server = null;
  let browser = null;
  try {
    const seed = spawnSync(
      python.command,
      [...python.prefix, "-B", "-X", "utf8", "-c", SEED_SCRIPT, dbPath, projectDir,
        token, memo, projectLabel, savedTitle, privateKeyword],
      {cwd: REPO_ROOT, env, encoding: "utf8", timeout: 60000, windowsHide: true},
    );
    if (seed.error) throw seed.error;
    assert.equal(seed.status, 0, seed.stderr || seed.stdout);
    const started = await startApp(python, dbPath, env);
    server = started.child;
    assert.notEqual(started.port, 8765);
    const baseUrl = `http://127.0.0.1:${started.port}`;
    await waitHealthy(baseUrl, instance);

    // Real panel assets from this checkout are served by the isolated service.
    const fetched = {};
    for (const route of [
      "/", "/desktop", "/panel.js", "/layout.css", "/receipt.css",
      "/receipt-paper.webp", "/api/health", "/api/issue",
    ]) {
      fetched[route] = await request(baseUrl + route);
      assert.equal(fetched[route].status, 200, `Entry point ${route} should answer 200`);
    }
    for (const [route, filename] of [
      ["/desktop", "index.html"], ["/panel.js", "panel.js"],
      ["/layout.css", "layout.css"], ["/receipt.css", "receipt.css"],
    ]) {
      assert.ok(
        fetched[route].bytes.equals(fs.readFileSync(path.join(PANEL_DIR, filename))),
        `Served ${route} should be the real panel/${filename} asset`,
      );
    }
    for (const route of ["/", "/desktop"]) {
      const html = fetched[route].body;
      assert.ok(html.includes('data-theme="receipt"'));
      assert.ok(html.includes('href="/layout.css"') && html.includes('href="/receipt.css"'));
      assert.ok(html.includes('src="/panel.js"'));
      assert.ok(html.includes('id="export-edition"'));
      assert.ok(html.includes('id="personal-note"'));
      assert.ok(!html.includes("mobile.css") && !html.includes("export-hint"));
    }
    assert.equal(JSON.parse(fetched["/api/health"].body).service, "patchcue-news");

    // Static source guard around the production export function.
    const panelSource = fs.readFileSync(path.join(PANEL_DIR, "panel.js"), "utf8");
    const start = panelSource.indexOf("function downloadEdition()");
    const end = panelSource.indexOf('$("export-edition").addEventListener', start);
    assert.ok(start >= 0 && end > start, "downloadEdition() should be present in panel.js");
    const exportSource = panelSource.slice(start, end);
    for (const forbidden of [
      "note", "reason", "connections", "connectionHealth", "activity", "project",
      "keywords", "prefs", "skipped", "saved", "localhost", "127.0.0.1", "fetch(",
      "sessionStorage", "XMLHttpRequest", "WebSocket",
    ]) {
      assert.ok(
        !exportSource.includes(forbidden),
        `downloadEdition source mentions private or network token: ${forbidden}`,
      );
    }
    for (const required of [
      "state.issue", "state.topics", "state.day", "sourceName(item.source)",
      "item.title", "item.summary", "item.url", "item.coverage", "item.kind",
      'page.documentElement.lang = "en"', "charset", 'rel = "noopener noreferrer"',
      "T12:00:00", "Dawnfold-${state.day}.html", "text/html;charset=utf-8",
      "viewport-fit=cover", "env(safe-area-inset-left)", "@media print",
      "prefers-color-scheme: dark", "text-size-adjust: 100%",
      "overflow-wrap:anywhere", "min-height: 44px",
    ]) {
      assert.ok(exportSource.includes(required), `downloadEdition source should contain: ${required}`);
    }

    browser = await chromium.launch({
      headless: true,
      args: ["--disable-background-networking", "--disable-component-update", "--no-first-run"],
    });
    const liveErrors = [];
    const externalRequests = [];
    const context = await browser.newContext({viewport: {width: 364, height: 900}, locale: "en-US"});
    await context.route("**/*", route => {
      const url = route.request().url();
      if (url === baseUrl || url.startsWith(baseUrl + "/")) return route.continue();
      if (url.startsWith("blob:") || url.startsWith("data:")) return route.continue();
      externalRequests.push(url);
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.setDefaultNavigationTimeout(60000);
    page.on("pageerror", error => liveErrors.push("live: " + error.message));
    await page.goto(baseUrl + "/desktop");
    await waitReady(page);

    const state = await issue(page);
    assert.equal(state.issue.length, 6);
    assert.equal(state.note, memo);
    assert.equal(state.connections.length, 1);
    assert.ok(state.connections[0].root.includes(path.basename(projectDir)));
    assert.equal(state.connections[0].label, projectLabel);
    assert.ok(state.activity.projects.some(project =>
      project.label === projectLabel &&
      project.directions.includes("Testing and delivery") &&
      project.directions.includes("Interface design")));
    assert.equal(state.saved.length, 1);
    assert.equal(state.saved[0].title, savedTitle);
    assert.deepEqual(state.prefs.keywords, [privateKeyword]);
    assert.equal(state.activityPersonalize, true);
    assert.ok(state.issue.some(item => item.reason === "follow"));
    assert.ok(state.issue.every(item => !Object.hasOwn(item, "project")),
      "Published snapshots should omit private project labels");
    assert.ok(state.issue.some(item => item.reason === "recurring"));
    assert.ok(state.issue.some(item => item.kind === "video"));
    assert.ok(state.issue.some(item => item.coverage.length > 0));
    assert.ok(state.issue.some(item => item.title.length > 100));
    assert.ok(state.issue.some(item => item.summary.length > 150));

    assert.equal(await page.locator("#personal-note").inputValue(), memo);
    const reasonTexts = await page.locator(".story .reason")
      .evaluateAll(nodes => nodes.map(node => node.innerText));
    assert.ok(reasonTexts.some(text => text.includes("Why this story") && text.includes("You follow")));
    assert.ok(reasonTexts.every(text => !text.includes(projectLabel)));
    assert.ok(reasonTexts.some(text => text.includes("come up repeatedly") && text.includes("conversations")));

    // The live English receipt visual baseline is still present.
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), "receipt");
    const exportButton = page.locator("#export-edition");
    assert.equal((await exportButton.innerText()).trim(), "Download offline summaries");
    assert.equal(await exportButton.isEnabled(), true);
    assert.equal(await page.locator("#export-hint").count(), 0);
    const receiptWidth = await page.locator(".receipt").evaluate(node => node.getBoundingClientRect().width);
    assert.ok(receiptWidth > 300 && receiptWidth <= 372, `Unexpected receipt width ${receiptWidth}`);
    const receiptBackground = await page.locator(".receipt").evaluate(node =>
      getComputedStyle(node, "::before").backgroundImage);
    assert.ok(
      receiptBackground.includes("receipt-paper.webp"),
      "Live receipt should still paint the original receipt-paper.webp background",
    );

    // Click the actual production download button and inspect the saved bytes.
    const downloadPath = path.join(workspace, "Dawnfold-download.html");
    const downloaded = await downloadEdition(page, downloadPath);
    assert.equal(downloaded.suggested, `Dawnfold-${state.day}.html`);
    const rawBytes = downloaded.bytes;
    assert.ok(rawBytes.length > 1000, "Downloaded edition should not be empty");
    assert.ok(rawBytes.length < 64 * 1024, `Downloaded edition should stay lightweight (${rawBytes.length} bytes)`);
    assert.ok(!rawBytes.includes(0), "Downloaded edition must not contain NUL bytes");
    const html = new TextDecoder("utf-8", {fatal: true}).decode(rawBytes);
    assert.equal(Buffer.compare(rawBytes, Buffer.from(html, "utf8")), 0, "Downloaded bytes should be valid UTF-8");
    assert.equal(rawBytes.subarray(0, 15).toString("ascii"), "<!doctype html>");
    assert.ok(!html.includes("\uFFFD"), "Downloaded edition must not contain replacement characters");
    assert.ok(html.includes('<html lang="en">'));
    assert.ok(html.includes("<title>Dawnfold — A personal newspaper</title>"));
    assert.ok(html.includes('<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'));
    assert.ok(html.includes('<meta name="color-scheme" content="light dark">'));
    assert.ok(!/user-scalable\s*=\s*(no|0)/i.test(html));
    assert.ok(!/maximum-scale/i.test(html));
    assert.ok(!html.includes("<script") && !html.includes("<link"));
    assert.ok(html.includes("<time datetime="), "Edition metadata should contain a time element");
    const styleMatches = html.match(/<style>([\s\S]*?)<\/style>/g) || [];
    assert.equal(styleMatches.length, 1, "Edition should embed exactly one stylesheet");
    const css = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || "";
    assertStyleMarkers(css, "downloaded edition");
    assertSelfContained(html);
    assertPrivateExcluded(html, [
      memo, projectLabel, path.basename(projectDir), projectDir, savedTitle, privateKeyword,
    ]);
    assert.deepEqual(liveErrors, [], `Live page errors: ${liveErrors.join("; ")}`);
    assert.deepEqual(externalRequests, [], `Live download made external requests: ${externalRequests.join(", ")}`);
    await context.close();

    // Open the downloaded file as a local file, offline, at phone CSS widths.
    const fileUrl = pathToFileURL(downloadPath).href;
    const layouts = {};
    const scaledResults = {};
    const themes = {};
    const screenshots = [];
    for (const width of WIDTHS) {
      const {context: phoneContext, page: phone, requests, errors: phoneErrors} =
        await openOffline(browser, fileUrl, width);
      assert.equal(
        await phone.evaluate(() => location.protocol),
        "file:",
        `Offline page at ${width}px should load from file://`,
      );
      for (const url of requests) {
        assert.ok(url.startsWith("file:"), `Offline edition at ${width}px requested remote URL ${url}`);
      }
      assert.ok(!requests.some(url => /^https?:/i.test(url)), "Offline edition must make zero remote requests");
      const layout = await measure(phone);
      assertLayout(layout, width, `downloaded edition ${width}px`);
      assertTapTargets(layout, `downloaded edition ${width}px`);
      assert.ok(layout.bodyFont >= 16, `Body text at ${width}px should be at least 16px`);
      assert.deepEqual(phoneErrors, []);

      if (width === 364) {
        const content = await phone.evaluate(({day, items}) => {
          const edition = new Intl.DateTimeFormat("en-US", {dateStyle: "medium"})
            .format(new Date(day + "T12:00:00"));
          const dates = items.map(item =>
            new Intl.DateTimeFormat("en-US", {month: "short", day: "numeric"})
              .format(new Date(item.at * 1000)));
          const style = document.querySelector("style");
          return {
            lang: document.documentElement.lang,
            title: document.title,
            edition,
            dates,
            headerText: document.querySelector("header")?.textContent || "",
            headings: [...document.querySelectorAll("h1,h2")].map(node => node.tagName),
            h1Text: document.querySelector("h1")?.textContent || "",
            styleCount: document.querySelectorAll("style").length,
            styleText: style ? style.textContent : "",
            metaViewport: document.querySelector('meta[name="viewport"]')?.getAttribute("content") || "",
            metaColorScheme: document.querySelector('meta[name="color-scheme"]')?.getAttribute("content") || "",
            externals: document.querySelectorAll(
              "script,link,img,iframe,object,embed,form,video,audio,source,canvas").length,
            articles: [...document.querySelectorAll("article")].map(article => ({
              info: article.querySelector("small")?.textContent || "",
              timeValue: article.querySelector("small time")?.getAttribute("datetime") || null,
              timeText: article.querySelector("small time")?.textContent || "",
              title: article.querySelector("h2")?.textContent || "",
              summary: article.querySelector("p")?.textContent || "",
              links: [...article.querySelectorAll("a")].map(link => ({
                href: link.getAttribute("href"),
                rel: link.getAttribute("rel"),
                target: link.getAttribute("target"),
                text: link.textContent,
              })),
            })),
          };
        }, {day: state.day, items: state.issue});
        assert.equal(content.lang, "en");
        assert.equal(content.title, "Dawnfold — A personal newspaper");
        assert.equal(content.h1Text, "DAWNFOLD");
        assert.equal(content.headerText, "DAWNFOLDA personal newspaper" + content.edition);
        assert.deepEqual(content.headings, ["H1", ...state.issue.map(() => "H2")]);
        assert.equal(content.styleCount, 1);
        assert.equal(content.externals, 0);
        assert.equal(content.metaViewport, "width=device-width, initial-scale=1, viewport-fit=cover");
        assert.equal(content.metaColorScheme, "light dark");
        assertStyleMarkers(content.styleText, "offline DOM stylesheet");
        assert.equal(content.articles.length, state.issue.length);

        let coverageFound = false;
        state.issue.forEach((item, index) => {
          const article = content.articles[index];
          assert.equal(
            article.info,
            [state.topics[item.topic], state.sources[item.source].name, content.dates[index]]
              .join(" · "),
            `Article ${index} metadata should keep topic, publisher and local date`,
          );
          assert.equal(article.timeValue, new Date(item.at * 1000).toISOString());
          assert.equal(article.timeText, content.dates[index]);
          assert.equal(article.title, item.title);
          assert.equal(article.summary, item.summary);
          const original = article.links[0];
          assert.equal(original.href, item.url);
          assert.equal(original.rel, "noopener noreferrer");
          assert.equal(original.target, null);
          assert.equal(original.text, item.kind === "video" ? "Watch video ↗" : "Read original ↗");
          assert.equal(article.links.length, 1 + item.coverage.length);
          for (const link of article.links) {
            assert.match(link.href, /^https:\/\/example\.invalid\//);
            assert.equal(link.rel, "noopener noreferrer");
            assert.equal(link.target, null);
          }
          item.coverage.forEach((coverage, coverageIndex) => {
            coverageFound = true;
            const related = article.links[1 + coverageIndex];
            assert.equal(related.href, coverage.url);
            assert.equal(
              related.text,
              state.sources[coverage.source].name + " · " + coverage.title,
            );
          });
        });
        assert.ok(coverageFound, "Fixture should exercise a related-coverage link");
        assert.ok(state.issue.some(item => item.title.includes("Unbroken")), "Long title should be exported");
        assert.ok(state.issue.some(item => item.summary.includes("Y".repeat(40))), "Long summary should be exported");
        assert.ok(state.issue.some(item => item.coverage.some(row => row.title.includes("Unbroken"))));
        assertPrivateExcluded(html, [
          memo, projectLabel, path.basename(projectDir), projectDir, savedTitle, privateKeyword,
        ]);

        // System dark theme and print theme, including print outranking dark.
        await phone.emulateMedia({media: "screen", colorScheme: "light"});
        const light = await themeColors(phone);
        assert.equal(light.printMedia, false);
        assert.equal(light.darkScheme, false);
        assert.ok(light.bgLuminance > 0.75, `Light background should be light: ${light.background}`);
        assert.ok(light.bodyContrast >= 4.5, `Light body contrast ${light.bodyContrast}`);
        assert.ok(light.linkContrast >= 4.5, `Light link contrast ${light.linkContrast}`);
        assert.ok(light.metaContrast >= 4.5, `Light meta contrast ${light.metaContrast}`);
        themes.light = light;
        screenshots.push(path.join(outputRoot, "patchcue-mobile-edition-364.png"));
        await phone.screenshot({path: screenshots[screenshots.length - 1]});

        await phone.emulateMedia({media: "screen", colorScheme: "dark"});
        const dark = await themeColors(phone);
        assert.equal(dark.darkScheme, true);
        assert.notEqual(dark.background, light.background);
        assert.notEqual(dark.color, light.color);
        assert.ok(dark.bgLuminance < 0.2, `Dark background should be dark: ${dark.background}`);
        assert.ok(dark.bodyContrast >= 4.5, `Dark body contrast ${dark.bodyContrast}`);
        assert.ok(dark.linkContrast >= 4.5, `Dark link contrast ${dark.linkContrast}`);
        assert.ok(dark.metaContrast >= 4.5, `Dark meta contrast ${dark.metaContrast}`);
        themes.dark = dark;
        screenshots.push(path.join(outputRoot, "patchcue-mobile-edition-dark-364.png"));
        await phone.screenshot({path: screenshots[screenshots.length - 1]});

        await phone.emulateMedia({media: "print", colorScheme: "dark"});
        const print = await themeColors(phone);
        assert.equal(print.printMedia, true);
        assert.ok(print.bgLuminance > 0.9, `Print background should be white: ${print.background}`);
        assert.ok(print.colorLuminance < 0.1, `Print text should be black: ${print.color}`);
        assert.ok(print.bodyContrast >= 4.5, `Print body contrast ${print.bodyContrast}`);
        assert.ok(print.linkContrast >= 4.5, `Print link contrast ${print.linkContrast}`);
        assert.ok(print.metaContrast >= 4.5, `Print meta contrast ${print.metaContrast}`);
        assert.equal(print.maxWidth, "none");
        assert.equal(print.paddingTop, "0px");
        themes.print = print;

        await phone.emulateMedia({media: "screen", colorScheme: "light"});
        await assertAxe(phone, "downloaded edition 364px");
      }

      // 200% text scaling: root font-size 200%, all widths, no overflow.
      if (SCALED_WIDTHS.includes(width)) {
        await phone.addStyleTag({content: "html { font-size: 200% !important; }"});
        const scaled = await measure(phone);
        assertLayout(scaled, width, `downloaded edition ${width}px at 200% text`);
        assertTapTargets(scaled, `downloaded edition ${width}px at 200% text`);
        assert.ok(
          scaled.bodyFont >= 31.5,
          `Body text at ${width}px/200% should be at least 32px (${scaled.bodyFont}px)`,
        );
        assert.ok(
          scaled.h1Font > layout.h1Font,
          `Heading at ${width}px should grow with 200% text (${layout.h1Font}px -> ${scaled.h1Font}px)`,
        );
        assert.deepEqual(phoneErrors, []);
        const tap = minTap(scaled);
        scaledResults[width] = {
          clientWidth: scaled.clientWidth,
          scrollWidth: scaled.scrollWidth,
          bodyFont: scaled.bodyFont,
          h1Font: scaled.h1Font,
          minTapHeight: tap.height,
          minTapWidth: tap.width,
        };
      }
      layouts[width] = {
        clientWidth: layout.clientWidth,
        scrollWidth: layout.scrollWidth,
        bodyFont: layout.bodyFont,
        links: layout.links.length,
        requests: requests.length,
        minTap: minTap(layout),
      };
      await phoneContext.close();
    }

    assert.deepEqual(liveErrors, []);
    assert.deepEqual(externalRequests, []);

    const resultPath = path.join(outputRoot, "mobile-edition-result.json");
    fs.writeFileSync(resultPath, JSON.stringify({
      url: baseUrl,
      editionDay: state.day,
      suggestedFilename: downloaded.suggested,
      exportBytes: rawBytes.length,
      exportChars: html.length,
      styleChars: css.length,
      styleBytes: Buffer.byteLength(css, "utf8"),
      articles: state.issue.length,
      widths: WIDTHS,
      layouts,
      fontScaling: {widths: SCALED_WIDTHS, results: scaledResults},
      themes,
      privacyExcluded: [
        "note", "saved-only story", "project label and folder", "activity directions",
        "private keyword", "conversation reason", "local loopback address", "script and subresources",
      ],
      axe: axeReport,
      screenshots,
    }, null, 2));
    console.log("Real panel assets matched disk; live receipt and #export-edition ready.");
    console.log(
      "Edition download", downloaded.suggested + ":", rawBytes.length, "bytes,", html.length,
      "chars; embedded stylesheet", css.length, "chars.",
    );
    console.log("Bytes UTF-8 round-trip;", WIDTHS.join("/"), "px offline layouts passed; zero remote requests.");
    console.log("200% text scaling passed at", SCALED_WIDTHS.join("/"), "px; long content stayed inside the viewport.");
    console.log("Dark, light and print theme colors/contrast checks passed.");
    console.log("Axe checks:", axeReport.scans.map(item => `${item.label}=${item.status}`).join(", "));
    console.log("Result", resultPath);
  } finally {
    if (browser) await browser.close();
    await stopApp(server);
    fs.rmSync(workspace, {recursive: true, force: true, maxRetries: 20, retryDelay: 100});
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
