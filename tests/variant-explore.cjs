// Offline UI check for the exploration preview inside Reading settings.
// Serves the real panel files from patchcue/panel over a disposable
// 127.0.0.1 server with synthetic /api/issue, /api/preferences and
// /api/preview fixtures, then drives the panel in headless Chromium.
// It never uses a real install, database, port 8765, or network access.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const {randomUUID} = require("node:crypto");

const PANEL_DIR = path.join(__dirname, "..", "patchcue", "panel");
const MIN_DEBOUNCE = 230;
const ASSETS = {
  "/": ["index.html", "text/html; charset=utf-8"],
  "/desktop": ["index.html", "text/html; charset=utf-8"],
  "/panel.js": ["panel.js", "text/javascript; charset=utf-8"],
  "/model-panel.js": ["model-panel.js", "text/javascript; charset=utf-8"],
  "/report-panel.js": ["report-panel.js", "text/javascript; charset=utf-8"],
  "/layout.css": ["layout.css", "text/css; charset=utf-8"],
  "/receipt.css": ["receipt.css", "text/css; charset=utf-8"],
  "/receipt-paper.webp": ["receipt-paper.webp", "image/webp"],
};

const TOPICS = {
  world: "World", economy: "Business", technology: "Technology",
  science: "Science & Health", climate: "Climate", culture: "Culture", society: "Society",
};
const SOURCES = {
  bbc: {name: "BBC News", url: "https://feeds.bbci.co.uk/news/world/rss.xml", kind: "article"},
  dw: {name: "DW", url: "https://rss.dw.com/rdf/rss-en-all", kind: "article"},
  quanta: {name: "Quanta Magazine", url: "https://www.quantamagazine.org/feed/", kind: "article"},
  ars: {name: "Ars Technica", url: "https://feeds.arstechnica.com/arstechnica/index", kind: "article"},
  "guardian-culture": {
    name: "The Guardian · Culture", url: "https://www.theguardian.com/uk/culture/rss", kind: "article",
  },
  "guardian-environment": {
    name: "The Guardian · Environment", url: "https://www.theguardian.com/uk/environment/rss", kind: "article",
  },
};

function localDay() {
  const date = new Date();
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()]
    .map(value => String(value).padStart(2, "0")).join("-");
}

const now = Math.floor(Date.now() / 1000);
const today = localDay();
const token = randomUUID().slice(0, 8);
let serial = 0;
function makeStory({key, title, topic, reason, source = "bbc", ...rest}) {
  serial += 1;
  return {
    id: serial.toString(16).padStart(24, "0"),
    title: `${title} ${token}`,
    summary: `Synthetic summary for ${key} ${token}.`,
    url: `https://example.invalid/${key}?ref=${token}`,
    source,
    at: now - serial * 60,
    kind: "article",
    topic,
    reason,
    coverage: [],
    ...rest,
  };
}

const follow1 = makeStory({key: "follow-1", title: "Synthetic follow story one", topic: "science", reason: "follow"});
const follow2 = makeStory({key: "follow-2", title: "Synthetic follow story two", topic: "science", reason: "follow"});
const follow3 = makeStory({key: "follow-3", title: "Synthetic follow story three", topic: "science", reason: "follow"});
const follow4 = makeStory({key: "follow-4", title: "Synthetic follow story four", topic: "science", reason: "follow"});
const follow5 = makeStory({key: "follow-5", title: "Synthetic follow story five", topic: "science", reason: "follow"});
const follow6 = makeStory({key: "follow-6", title: "Synthetic follow story six", topic: "science", reason: "follow"});
const cultureExplore = makeStory({
  key: "discover-culture", title: "Synthetic culture discovery one", topic: "culture",
  reason: "explore", discovery: "outside", source: "guardian-culture",
});
const technologyExplore = makeStory({
  key: "discover-technology",
  title: "Synthetic technology discovery " + "Z".repeat(72) + " second",
  topic: "technology", reason: "explore", discovery: "adjacent", via: "science", source: "ars",
});
const climateExplore = makeStory({
  key: "discover-climate", title: "Synthetic climate discovery three", topic: "climate",
  reason: "explore", discovery: "adjacent", via: "science", source: "guardian-environment",
});

const EDITIONS = {
  0: [follow1, follow2, follow3, follow4, follow5, follow6],
  1: [follow1, follow2, cultureExplore, follow3, follow4, follow5],
  2: [follow1, follow2, cultureExplore, follow3, technologyExplore, follow4],
  3: [follow1, follow2, cultureExplore, follow3, technologyExplore, climateExplore],
};
const ISSUE_TITLES = Object.fromEntries(
  Object.entries(EDITIONS).map(([level, items]) => [level, items.map(item => item.title)]));
const CURRENT_TITLES = ISSUE_TITLES[1];
const clone = value => JSON.parse(JSON.stringify(value));
const cloneIssue = level => clone(EDITIONS[level]);

const savedPrefs = {topics: ["science"], muted: [], explore: 1, sources: ["bbc"], keywords: []};
const room = {
  prefs: clone(savedPrefs),
  issueCalls: 0,
  previewCalls: [],
  preferenceCalls: [],
  previewBehaviors: [],
};

function snapshot() {
  return {
    day: today,
    checked: today,
    updated: now,
    refreshing: false,
    prefs: clone(room.prefs),
    health: {bbc: {status: "ok", lastSuccess: now, retryAt: 0, count: 6}},
    issue: cloneIssue(room.prefs.explore),
    saved: [],
    topics: TOPICS,
    sources: SOURCES,
    archivedSources: {},
    note: "",
    connections: [],
    connectionHealth: {},
    activity: {recurring: [], projects: []},
    activityPersonalize: true,
    opened: [],
    less: {},
    skipped: [],
  };
}

function sendJson(res, status, body) {
  if (res.destroyed || res.writableEnded) return false;
  const bytes = Buffer.from(JSON.stringify(body), "utf8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": bytes.length,
    "Cache-Control": "no-store",
    "Connection": "close",
  });
  res.end(bytes);
  return true;
}

function readJson(req, callback) {
  const chunks = [];
  req.on("data", chunk => chunks.push(chunk));
  req.on("end", () => {
    let body;
    try {
      body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    } catch {
      callback(null);
      return;
    }
    callback(body && typeof body === "object" && !Array.isArray(body) ? body : null);
  });
  req.on("error", () => {});
}

function handle(req, res) {
  res.on("error", () => {});
  const route = req.url || "";
  if (req.method === "GET" && ASSETS[route]) {
    const [file, media] = ASSETS[route];
    const bytes = fs.readFileSync(path.join(PANEL_DIR, file));
    res.writeHead(200, {
      "Content-Type": media,
      "Content-Length": bytes.length,
      "Cache-Control": "no-cache",
      "Connection": "close",
    });
    res.end(bytes);
    return;
  }
  if (req.method === "GET" && route === "/api/issue") {
    room.issueCalls += 1;
    sendJson(res, 200, snapshot());
    return;
  }
  if (req.method === "POST" && route === "/api/preview") {
    readJson(req, body => {
      if (!body) {
        sendJson(res, 400, {error: "Invalid request."});
        return;
      }
      const record = {body, at: Date.now(), aborted: false};
      room.previewCalls.push(record);
      res.on("close", () => {
        if (!res.writableEnded) record.aborted = true;
      });
      if (!Number.isInteger(body.explore) || !EDITIONS[body.explore]) {
        sendJson(res, 400, {error: "Choose an exploration level from 0 to 3."});
        return;
      }
      const behavior = room.previewBehaviors.shift();
      if (behavior) behavior(record, res);
      else sendJson(res, 200, {day: today, issue: cloneIssue(body.explore)});
    });
    return;
  }
  if (req.method === "POST" && route === "/api/preferences") {
    readJson(req, body => {
      if (!body) {
        sendJson(res, 400, {error: "Invalid request."});
        return;
      }
      room.preferenceCalls.push(body);
      if (!Array.isArray(body.topics) || !Array.isArray(body.muted) || !Array.isArray(body.sources) ||
          !Number.isInteger(body.explore) || !EDITIONS[body.explore]) {
        sendJson(res, 400, {error: "The settings contain an unknown option."});
        return;
      }
      const next = {topics: body.topics, muted: body.muted, sources: body.sources, explore: body.explore};
      if (Array.isArray(body.keywords) && body.keywords.length) next.keywords = body.keywords;
      room.prefs = next;
      sendJson(res, 200, snapshot());
    });
    return;
  }
  sendJson(res, 404, {error: "Page not found."});
}

function holdNextPreview() {
  const held = {};
  held.received = new Promise(resolve => {
    room.previewBehaviors.push((record, res) => {
      held.record = record;
      held.res = res;
      resolve(record);
    });
  });
  held.send = (status, body) => sendJson(held.res, status, body);
  return held;
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

const storyTitles = page => page.locator("#stories .story-title").allTextContents();

async function openSettings(page) {
  if (!(await page.locator("#preferences").evaluate(dialog => dialog.open))) {
    await page.locator("#settings:enabled").click();
    await page.locator("#preferences").waitFor({state: "visible"});
  }
}

function setExplore(page, value) {
  return page.locator("#explore").evaluate((input, amount) => {
    input.value = String(amount);
    input.dispatchEvent(new Event("input", {bubbles: true}));
  }, value);
}

function previewInfo(page) {
  return page.evaluate(() => {
    const box = document.getElementById("explore-preview");
    return {
      hidden: box.hidden,
      error: box.classList.contains("is-error"),
      status: document.getElementById("explore-preview-status").textContent,
      note: box.querySelector(".explore-preview-note")?.textContent || "",
      items: [...document.querySelectorAll("#explore-preview-list .explore-preview-story")].map(row => ({
        index: row.querySelector(".explore-preview-index")?.textContent || "",
        meta: row.querySelector(".explore-preview-meta")?.textContent || "",
        title: row.querySelector(".explore-preview-title")?.textContent || "",
        isNew: row.classList.contains("is-new"),
        isExplore: row.classList.contains("is-exploration"),
        newBadge: row.querySelector(".explore-preview-new")?.textContent || "",
      })),
    };
  });
}

async function waitPreview(page, levelName) {
  await page.waitForFunction(name => {
    const status = document.getElementById("explore-preview-status");
    return !document.getElementById("explore-preview").hidden &&
      status.textContent.startsWith(`Preview: ${name} exploration ·`) &&
      document.querySelectorAll("#explore-preview-list .explore-preview-story").length > 0;
  }, levelName, {timeout: 10000});
}

async function waitPreviewCleared(page) {
  await page.waitForFunction(() => {
    const box = document.getElementById("explore-preview");
    return box.hidden && !box.classList.contains("is-error") &&
      document.getElementById("explore-preview-status").textContent === "" &&
      document.querySelectorAll("#explore-preview-list .explore-preview-story").length === 0;
  });
}

(async () => {
  // Static checks: the preview lives in existing settings, keeps the receipt
  // theme, and adds no new stylesheet or theme.
  const html = fs.readFileSync(path.join(PANEL_DIR, "index.html"), "utf8");
  const panelSource = fs.readFileSync(path.join(PANEL_DIR, "panel.js"), "utf8");
  const receiptCss = fs.readFileSync(path.join(PANEL_DIR, "receipt.css"), "utf8");
  assert.ok(html.includes('data-theme="receipt"'));
  assert.equal((html.match(/<link rel="stylesheet"/g) || []).length, 2);
  const dialogStart = html.indexOf('id="preferences"');
  const dialogEnd = html.indexOf("</dialog>", dialogStart);
  const previewStart = html.indexOf('id="explore-preview"');
  assert.ok(dialogStart > 0 && previewStart > dialogStart && previewStart < dialogEnd,
    "Preview region should sit inside the existing Reading settings dialog");
  for (const marker of [
    'id="explore-preview-status"', 'role="status"', 'aria-live="polite"',
    'id="explore-preview-list"', 'class="explore-preview-note"',
  ]) {
    assert.ok(html.includes(marker), `index.html should include ${marker}`);
  }
  assert.ok(panelSource.includes('fetch("/api/preview"'));
  assert.ok(panelSource.includes("JSON.stringify({ explore: level })"));
  const previewCssStart = receiptCss.indexOf(".explore-preview {");
  const previewCssEnd = receiptCss.indexOf(".explore-preview .explore-preview-note", previewCssStart);
  const previewCss = receiptCss.slice(previewCssStart, previewCssEnd);
  assert.ok(previewCssStart >= 0 && previewCss.includes(".explore-preview-story"),
    "receipt.css should style the preview list with the existing receipt palette");
  assert.ok(!/@import|https?:|url\(/i.test(previewCss), "Preview CSS should not add external assets");
  console.log("Static checks passed: preview is inside existing receipt settings with no new theme.");

  let browser = null;
  let server = null;
  try {
    await new Promise((resolve, reject) => {
      server = http.createServer(handle);
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    assert.notEqual(server.address().port, 8765);
    const baseUrl = `http://127.0.0.1:${server.address().port}`;
    browser = await chromium.launch({
      headless: true,
      args: ["--disable-background-networking", "--disable-component-update", "--no-first-run"],
    });
    const context = await browser.newContext({viewport: {width: 364, height: 900}, locale: "en-US"});
    const pageErrors = [];
    const externalRequests = [];
    await context.route("**/*", route => {
      const url = route.request().url();
      if (url === baseUrl || url.startsWith(baseUrl + "/") ||
          url.startsWith("blob:") || url.startsWith("data:")) {
        return route.continue();
      }
      externalRequests.push(url);
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.setDefaultNavigationTimeout(30000);
    page.on("pageerror", error => pageErrors.push(error.message));
    await page.goto(baseUrl + "/desktop");
    await page.locator("#settings:enabled").waitFor();
    await page.locator("#refresh:enabled").waitFor();
    await page.locator("#stories .story").first().waitFor();

    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), "receipt");
    assert.deepEqual(await storyTitles(page), CURRENT_TITLES);
    assert.equal(room.previewCalls.length, 0);
    assert.equal(room.preferenceCalls.length, 0);

    // Opening settings shows the saved exploration level and requests nothing.
    await openSettings(page);
    assert.equal(await page.locator("#explore").inputValue(), "1");
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "");
    await sleep(350);
    assert.equal(room.previewCalls.length, 0, "Opening settings must not request a preview before a slider change");

    // Unsaved preference edits stay in the form and are not sent to the preview.
    await page.locator("#topics label").filter({hasText: "Culture"}).click();
    assert.equal(await page.locator('#topics input[value="culture"]').isChecked(), true);
    await page.locator("#keyword-settings summary").click();
    await page.locator("#keywords").fill("unsaved keyword");

    // A slider change previews the proposed edition and marks additions.
    await setExplore(page, 2);
    assert.equal(await page.locator("#explore-preview").isVisible(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Medium exploration…");
    assert.equal(await page.locator("#explore-preview-list .explore-preview-story").count(), 0);
    await waitPreview(page, "Medium");
    assert.equal(room.previewCalls.length, 1);
    assert.deepEqual(room.previewCalls[0].body, {explore: 2});
    assert.deepEqual(Object.keys(room.previewCalls[0].body), ["explore"]);
    const medium = await previewInfo(page);
    assert.equal(medium.hidden, false);
    assert.equal(medium.error, false);
    assert.equal(medium.status,
      "Preview: Medium exploration · 6 proposed stories, 1 new compared with your current edition.");
    assert.deepEqual(medium.items.map(item => item.title), ISSUE_TITLES[2]);
    assert.deepEqual(medium.items.map(item => item.index), ["01", "02", "03", "04", "05", "06"]);
    assert.deepEqual(medium.items.map(item => item.isNew), [false, false, false, false, true, false]);
    assert.deepEqual(medium.items.map(item => item.newBadge), ["", "", "", "", "New", ""]);
    assert.equal(medium.items[2].meta, "Discover / Culture");
    assert.equal(medium.items[2].isExplore, true);
    assert.equal(medium.items[4].isExplore, true);
    assert.ok(medium.items[4].meta.startsWith("Discover / Technology"));
    assert.equal(medium.items[4].title, technologyExplore.title);
    assert.ok(medium.note.includes("saved settings"));
    assert.ok(medium.note.includes("unsaved changes are not included"));
    // Unsaved edits survive the preview; nothing is saved or applied to the receipt.
    assert.equal(await page.locator('#topics input[value="culture"]').isChecked(), true);
    assert.equal(await page.locator("#keywords").inputValue(), "unsaved keyword");
    assert.equal(await page.locator("#explore").inputValue(), "2");
    assert.equal(await page.locator("#preferences").evaluate(dialog => dialog.open), true);
    assert.equal(room.prefs.explore, 1);
    assert.equal(room.preferenceCalls.length, 0);
    assert.deepEqual(await storyTitles(page), CURRENT_TITLES);

    // Returning to the saved level previews the current edition with no additions.
    await setExplore(page, 1);
    await waitPreview(page, "Light");
    const light = await previewInfo(page);
    assert.equal(light.status,
      "Preview: Light exploration · 6 proposed stories, no new stories compared with your current edition.");
    assert.deepEqual(light.items.map(item => item.title), CURRENT_TITLES);
    assert.deepEqual(light.items.map(item => item.isNew), [false, false, false, false, false, false]);
    assert.equal(await page.locator("#explore-preview-list .explore-preview-new").count(), 0);
    assert.equal(room.previewCalls.length, 2);
    assert.deepEqual(room.previewCalls[1].body, {explore: 1});

    // Rapid slider input is debounced to one request for the final value.
    await page.evaluate(() => {
      window.__exploreInputs = [];
      document.getElementById("explore").addEventListener("input", event => {
        window.__exploreInputs.push([Number(event.target.value), Date.now()]);
      });
    });
    const beforeDebounce = room.previewCalls.length;
    await page.locator("#explore").evaluate(input => {
      for (const value of [0, 3, 2]) {
        input.value = String(value);
        input.dispatchEvent(new Event("input", {bubbles: true}));
      }
    });
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Medium exploration…");
    const inputTimes = await page.evaluate(() => window.__exploreInputs);
    assert.deepEqual(inputTimes.map(item => item[0]), [0, 3, 2]);
    const lastInputAt = inputTimes[inputTimes.length - 1][1];
    await waitPreview(page, "Medium");
    await sleep(120);
    assert.equal(room.previewCalls.length, beforeDebounce + 1,
      "Rapid slider input should collapse into one preview request");
    const debounced = room.previewCalls[beforeDebounce];
    assert.deepEqual(debounced.body, {explore: 2});
    assert.ok(debounced.at - lastInputAt >= MIN_DEBOUNCE,
      `Preview request waited only ${debounced.at - lastInputAt} ms after the last slider input`);
    const debouncedPreview = await previewInfo(page);
    assert.equal(debouncedPreview.status,
      "Preview: Medium exploration · 6 proposed stories, 1 new compared with your current edition.");

    // Keyboard operation updates the hint, preview, and keeps focus on the slider.
    await page.locator("#explore").focus();
    assert.equal(await page.evaluate(() => document.activeElement?.id), "explore");
    const beforeKeyboard = room.previewCalls.length;
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.locator("#explore").inputValue(), "3");
    assert.equal(await page.locator("#explore").getAttribute("aria-valuetext"), "High");
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing High exploration…");
    await waitPreview(page, "High");
    const high = await previewInfo(page);
    assert.equal(high.status,
      "Preview: High exploration · 6 proposed stories, 2 new compared with your current edition.");
    assert.deepEqual(high.items.map(item => item.title), ISSUE_TITLES[3]);
    assert.deepEqual(high.items.map(item => item.isNew), [false, false, false, false, true, true]);
    assert.deepEqual(high.items.map(item => item.newBadge), ["", "", "", "", "New", "New"]);
    assert.equal(await page.evaluate(() => document.activeElement?.id), "explore",
      "Keyboard focus should stay on the slider while the preview renders");
    assert.equal(room.previewCalls.length, beforeKeyboard + 1);
    assert.deepEqual(room.previewCalls[beforeKeyboard].body, {explore: 3});

    await page.keyboard.press("Home");
    assert.equal(await page.locator("#explore").inputValue(), "0");
    assert.equal(await page.locator("#explore").getAttribute("aria-valuetext"), "Off");
    await waitPreview(page, "Off");
    const off = await previewInfo(page);
    assert.equal(off.status,
      "Preview: Off exploration · 6 proposed stories, 1 new compared with your current edition.");
    assert.deepEqual(off.items.map(item => item.title), ISSUE_TITLES[0]);
    assert.deepEqual(off.items.map(item => item.isNew), [false, false, false, false, false, true]);
    assert.equal(off.items[5].newBadge, "New");
    assert.equal(off.items[5].meta, "Science & Health");
    assert.equal(room.previewCalls.length, beforeKeyboard + 2);
    assert.deepEqual(room.previewCalls[beforeKeyboard + 1].body, {explore: 0});
    assert.equal(await page.evaluate(() => document.activeElement?.id), "explore");

    // Latest request wins: a slower older success cannot replace the newer preview.
    const beforeLatest = room.previewCalls.length;
    const slow = holdNextPreview();
    await setExplore(page, 1);
    await slow.received;
    assert.deepEqual(slow.record.body, {explore: 1});
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Light exploration…");
    await setExplore(page, 3);
    await waitPreview(page, "High");
    const latest = await previewInfo(page);
    assert.equal(latest.status,
      "Preview: High exploration · 6 proposed stories, 2 new compared with your current edition.");
    assert.deepEqual(latest.items.map(item => item.title), ISSUE_TITLES[3]);
    assert.deepEqual(latest.items.map(item => item.isNew), [false, false, false, false, true, true]);
    slow.send(200, {day: today, issue: cloneIssue(1)});
    await sleep(200);
    const afterStaleSuccess = await previewInfo(page);
    assert.equal(afterStaleSuccess.error, false);
    assert.equal(afterStaleSuccess.status, latest.status);
    assert.deepEqual(afterStaleSuccess.items.map(item => item.title), ISSUE_TITLES[3]);
    assert.deepEqual(afterStaleSuccess.items.map(item => item.isNew), [false, false, false, false, true, true]);
    assert.deepEqual(room.previewCalls.slice(beforeLatest).map(call => call.body),
      [{explore: 1}, {explore: 3}]);

    // Stale failure: an older request failing late must not clear or mark the newer preview.
    const beforeStaleFailure = room.previewCalls.length;
    const failing = holdNextPreview();
    await setExplore(page, 0);
    await failing.received;
    assert.deepEqual(failing.record.body, {explore: 0});
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Off exploration…");
    await setExplore(page, 2);
    await waitPreview(page, "Medium");
    const beforeLateFailure = await previewInfo(page);
    assert.equal(beforeLateFailure.status,
      "Preview: Medium exploration · 6 proposed stories, 1 new compared with your current edition.");
    failing.send(503, {error: "Stale exploration failure."});
    await sleep(200);
    const afterLateFailure = await previewInfo(page);
    assert.equal(afterLateFailure.error, false);
    assert.ok(!afterLateFailure.status.includes("Stale exploration failure"));
    assert.equal(afterLateFailure.status, beforeLateFailure.status);
    assert.deepEqual(afterLateFailure.items.map(item => item.title), ISSUE_TITLES[2]);
    assert.deepEqual(afterLateFailure.items.map(item => item.isNew), [false, false, false, false, true, false]);
    assert.equal(room.previewCalls.length, beforeStaleFailure + 2);

    // A failure for the latest request is shown without keeping an older list, and recovers.
    const beforeFailure = room.previewCalls.length;
    const failingLatest = holdNextPreview();
    await setExplore(page, 0);
    await failingLatest.received;
    failingLatest.send(503, {error: "Preview source is busy."});
    await page.waitForFunction(() => document.getElementById("explore-preview-status").textContent ===
      "Couldn’t preview Off exploration. Preview source is busy.");
    const failed = await previewInfo(page);
    assert.equal(failed.error, true);
    assert.equal(failed.hidden, false);
    assert.equal(failed.items.length, 0);
    assert.equal(await page.locator("#preferences").evaluate(dialog => dialog.open), true);
    assert.equal(await page.evaluate(() => document.activeElement?.id), "explore");
    await setExplore(page, 1);
    assert.equal((await previewInfo(page)).error, false);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Light exploration…");
    await waitPreview(page, "Light");
    const recovered = await previewInfo(page);
    assert.equal(recovered.error, false);
    assert.deepEqual(recovered.items.map(item => item.title), CURRENT_TITLES);
    assert.equal(room.previewCalls.length, beforeFailure + 2);

    // Escape closes settings, clears the preview, and does not save or change the receipt.
    await page.keyboard.press("Escape");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-list .explore-preview-story").count(), 0);
    assert.equal(room.prefs.explore, 1);
    assert.equal(room.preferenceCalls.length, 0);
    assert.deepEqual(await storyTitles(page), CURRENT_TITLES);

    // Reopening starts clean at the saved level and does not request or reuse a preview.
    const beforeReopen = room.previewCalls.length;
    await openSettings(page);
    assert.equal(await page.locator("#explore").inputValue(), "1");
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "");
    await sleep(400);
    assert.equal(room.previewCalls.length, beforeReopen, "Reopening settings must not request a preview");

    // Closing before the debounce fires cancels the pending request. The input
    // and close click run in one page task so the check does not race the delay.
    const beforePendingClose = room.previewCalls.length;
    const pendingStatus = await page.locator("#explore").evaluate(input => {
      input.value = "3";
      input.dispatchEvent(new Event("input", {bubbles: true}));
      const status = document.getElementById("explore-preview-status").textContent;
      document.getElementById("close-preferences").click();
      return status;
    });
    assert.equal(pendingStatus, "Previewing High exploration…");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);
    await sleep(450);
    assert.equal(room.previewCalls.length, beforePendingClose,
      "Closing settings must cancel the debounced preview request");

    // A late response after closing cannot repopulate the preview.
    await openSettings(page);
    const beforeLateClose = room.previewCalls.length;
    const late = holdNextPreview();
    await setExplore(page, 0);
    await late.received;
    assert.equal(await page.locator("#explore-preview-status").textContent(), "Previewing Off exploration…");
    await page.keyboard.press("Escape");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);
    late.send(200, {day: today, issue: cloneIssue(0)});
    await sleep(250);
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "");
    assert.equal(await page.locator("#explore-preview-list .explore-preview-story").count(), 0);
    await openSettings(page);
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "");
    assert.equal(await page.locator("#explore").inputValue(), "1");
    assert.equal(room.previewCalls.length, beforeLateClose + 1);
    assert.equal(room.prefs.explore, 1);
    assert.equal(room.preferenceCalls.length, 0);

    // Saving still applies the selected preferences and then updates the receipt.
    await setExplore(page, 3);
    await waitPreview(page, "High");
    const beforeSave = await previewInfo(page);
    assert.equal(beforeSave.status,
      "Preview: High exploration · 6 proposed stories, 2 new compared with your current edition.");
    assert.deepEqual(await storyTitles(page), CURRENT_TITLES,
      "Preview must not change the receipt before settings are saved");
    const pendingSave = page.waitForResponse(response =>
      response.url().endsWith("/api/preferences") && response.request().method() === "POST");
    await page.locator("#apply-settings").click();
    const saveResponse = await pendingSave;
    assert.equal(saveResponse.status(), 200);
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);
    await page.waitForFunction(titles => {
      const shown = [...document.querySelectorAll("#stories .story-title")].map(node => node.textContent);
      return shown.length === titles.length && shown.every((title, index) => title === titles[index]);
    }, ISSUE_TITLES[3]);
    assert.equal(room.preferenceCalls.length, 1);
    const savedBody = room.preferenceCalls[0];
    assert.equal(savedBody.explore, 3);
    assert.deepEqual(savedBody.topics, ["science"]);
    assert.deepEqual(savedBody.muted, []);
    assert.deepEqual(savedBody.sources, ["bbc"]);
    assert.deepEqual(savedBody.keywords, []);
    assert.deepEqual(savedBody.previous, savedPrefs);
    assert.equal(room.prefs.explore, 3);
    assert.deepEqual(await storyTitles(page), ISSUE_TITLES[3]);
    assert.equal(await page.locator("#notice-text").textContent(), "Reading settings saved.");

    await page.locator("#settings:enabled").click();
    await page.locator("#preferences").waitFor({state: "visible"});
    assert.equal(await page.locator("#explore").inputValue(), "3");
    assert.equal(await page.locator("#explore-preview").isHidden(), true);
    assert.equal(await page.locator("#explore-preview-status").textContent(), "");
    await page.keyboard.press("Escape");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);

    // Narrow dialog check with the long preview title visible: no horizontal overflow.
    await page.setViewportSize({width: 320, height: 760});
    await openSettings(page);
    await setExplore(page, 2);
    await waitPreview(page, "Medium");
    const layout = await page.evaluate(() => {
      const dialog = document.getElementById("preferences");
      const preview = document.getElementById("explore-preview");
      const bounds = dialog.getBoundingClientRect();
      return {
        theme: document.documentElement.dataset.theme,
        stylesheets: [...document.querySelectorAll('link[rel="stylesheet"]')]
          .map(link => link.getAttribute("href")),
        dialogClientWidth: dialog.clientWidth,
        dialogScrollWidth: dialog.scrollWidth,
        dialogLeft: bounds.left,
        dialogRight: bounds.right,
        previewScrollWidth: preview.scrollWidth,
        previewClientWidth: preview.clientWidth,
        titles: [...document.querySelectorAll(".explore-preview-title")].map(node => {
          const box = node.getBoundingClientRect();
          return {text: node.textContent, left: box.left, right: box.right};
        }),
      };
    });
    assert.equal(layout.theme, "receipt");
    assert.deepEqual(layout.stylesheets, ["/layout.css", "/receipt.css"]);
    assert.equal(layout.dialogScrollWidth, layout.dialogClientWidth,
      "Preview must not make the settings dialog scroll horizontally");
    assert.ok(layout.previewScrollWidth <= layout.previewClientWidth + 1,
      "Preview list should stay inside the dialog width");
    assert.ok(layout.dialogLeft >= -0.5 && layout.dialogRight <= 320.5,
      `Settings dialog crosses viewport edge (${layout.dialogLeft}..${layout.dialogRight})`);
    for (const title of layout.titles) {
      assert.ok(title.left >= layout.dialogLeft - 0.5 && title.right <= layout.dialogRight + 0.5,
        `Preview title crosses dialog edge: ${title.text}`);
    }
    assert.ok(layout.titles.some(title => title.text.includes("Z".repeat(40))),
      "Long preview title should be present for the wrapping check");
    await page.keyboard.press("Escape");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await waitPreviewCleared(page);
    assert.deepEqual(await storyTitles(page), ISSUE_TITLES[3]);

    assert.equal(room.preferenceCalls.length, 1);
    assert.equal(room.issueCalls >= 1, true);
    assert.deepEqual(pageErrors, [], `Page errors: ${pageErrors.join("; ")}`);
    assert.deepEqual(externalRequests, [], `Unexpected external requests: ${externalRequests.join(", ")}`);

    console.log("Exploration preview checks passed; requests:",
      room.previewCalls.map(call => JSON.stringify(call.body)).join(", "));
    console.log("Debounced request waited", debounced.at - lastInputAt,
      "ms after the last slider input; keyboard, focus, stale, failure, close and save checks passed.");
    console.log("Saved preferences applied:", JSON.stringify(room.prefs));
  } finally {
    if (browser) await browser.close();
    if (server) {
      await new Promise(resolve => {
        try {
          server.close(resolve);
          server.closeAllConnections?.();
        } catch {
          resolve();
        }
      });
    }
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
