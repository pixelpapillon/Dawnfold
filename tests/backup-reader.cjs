// Starts the Playwright backup/restore check against a disposable PatchCue
// service from this checkout. It uses a temporary database, a fresh loopback
// port, isolated profile directories, and synthetic notes/settings only.
// Never point it at a live install, port 8765, or real user data.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const {spawn, spawnSync} = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const {randomUUID} = require("node:crypto");

const REPO_ROOT = path.resolve(__dirname, "..");
const LEGACY_NAME = "before-install-20260101-000000.sqlite3";
const SEED_SCRIPT = `
import json
import sqlite3
import sys
import time
from pathlib import Path

from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, Newsroom

db, legacy, token = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
now = int(time.time())
room = Newsroom(db)
room.write(prefs=dict(DEFAULTS, sources=[]))
story = {
    "id": "c" * 24,
    "title": "Legacy synthetic archive " + token,
    "summary": "Synthetic legacy summary " + token,
    "at": now - 60,
    "url": "https://example.invalid/legacy",
    "source": "bbc",
    "topics": ["world"],
    "kind": "article",
}
legacy.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(legacy) as conn:
    conn.execute("PRAGMA application_id = %d" % NEWS_DB_ID)
    conn.execute("PRAGMA user_version = 1")
    conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
    conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
        ("note", json.dumps("Synthetic legacy note " + token)),
        ("prefs", json.dumps(dict(DEFAULTS, explore=1, sources=[]))),
        ("cache", json.dumps({"bbc": {"status": "ok", "at": now, "stories": [story]}})),
        ("saved", json.dumps({story["id"]: dict(story, savedAt=now - 30)})),
    ])
`;

let appUrl = "";

function resolvePython() {
  const configured = (process.env.PATCHCUE_TEST_PYTHON || "").trim().replace(/^"|"$/g, "");
  if (configured) {
    if (fs.existsSync(configured)) return {command: configured, prefix: []};
    const parts = configured.split(/\s+/).filter(Boolean);
    if (parts.length > 1) return {command: parts[0], prefix: parts.slice(1)};
    return {command: configured, prefix: []};
  }
  return {command: process.platform === "win32" ? "python" : "python3", prefix: []};
}

function requestJson(url) {
  return new Promise((resolve, reject) => {
    const request = http.get(url, response => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", chunk => { body += chunk; });
      response.on("end", () => {
        try {
          resolve({status: response.statusCode, body: JSON.parse(body)});
        } catch (error) {
          reject(error);
        }
      });
    });
    request.setTimeout(10000, () => request.destroy(new Error("Health request timed out.")));
    request.on("error", reject);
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
      const response = await requestJson(baseUrl + "/api/health");
      if (response.status === 200 && response.body.instance === instance) return;
      lastError = new Error(`Unexpected health response: ${JSON.stringify(response)}`);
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
const backups = page => page.evaluate(async () => (await fetch("/api/backups")).json());

function observe(page, label, errors) {
  page.setDefaultTimeout(15000);
  page.setDefaultNavigationTimeout(60000);
  page.on("pageerror", error => errors.push(`${label}: ${error.message}`));
}

async function waitReady(page) {
  await page.locator("#settings:enabled").waitFor({timeout: 60000});
  await page.locator("#refresh:enabled").waitFor({timeout: 60000});
  await page.locator("#personal-note").waitFor({state: "visible"});
}

async function load(page) {
  await page.goto(appUrl);
  await waitReady(page);
}

async function saveNote(page, text) {
  await page.locator("#personal-note").fill(text);
  const pending = page.waitForResponse(response =>
    response.url().endsWith("/api/note") && response.request().method() === "POST");
  await page.locator("#save-note").click();
  const response = await pending;
  assert.equal(response.status(), 200);
  await page.locator("#note-status").filter({hasText: "Saved on this device"}).waitFor();
  assert.equal(await page.locator("#personal-note").inputValue(), text);
}

async function openSettings(page) {
  if (!(await page.locator("#preferences").evaluate(dialog => dialog.open))) {
    await page.locator("#settings:enabled").click();
    await page.locator("#preferences").waitFor({state: "visible"});
  }
}

async function closePreferences(page) {
  if (await page.locator("#preferences").evaluate(dialog => dialog.open)) {
    await page.locator("#close-preferences").click();
    await page.locator("#preferences").waitFor({state: "hidden"});
  }
}

async function setExplore(page, value) {
  await page.locator("#explore").evaluate((input, amount) => {
    input.value = String(amount);
    input.dispatchEvent(new Event("input", {bubbles: true}));
  }, value);
}

async function openKeywords(page) {
  const details = page.locator("#keyword-settings");
  if (!(await details.evaluate(node => node.open))) {
    await details.locator("summary").click();
  }
  await page.locator("#keywords").waitFor({state: "visible"});
}

async function submitSettings(page, expectedStatus) {
  const pending = page.waitForResponse(response =>
    response.url().endsWith("/api/preferences") && response.request().method() === "POST");
  await page.locator("#apply-settings").click();
  const response = await pending;
  assert.equal(response.status(), expectedStatus);
  return response.json();
}

async function openBackupPanel(page) {
  await openSettings(page);
  const details = page.locator("#backup-settings");
  if (!(await details.evaluate(node => node.open))) {
    const listed = page.waitForResponse(response =>
      response.url().endsWith("/api/backups") && response.request().method() === "GET");
    await details.locator("summary").click();
    await listed;
  }
  await page.waitForFunction(() => {
    const status = document.getElementById("backup-status").textContent;
    const button = document.getElementById("backup-now");
    return !button.disabled && !/^(Checking backups|Saving a local copy)/.test(status);
  });
}

async function createBackup(page) {
  await openBackupPanel(page);
  const pending = page.waitForResponse(response =>
    response.url().endsWith("/api/backups") && response.request().method() === "POST");
  await page.locator("#backup-now").click();
  const response = await pending;
  assert.equal(response.status(), 200);
  const created = await response.json();
  assert.match(created.name, /^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$/);
  await page.locator("#backup-status").filter({hasText: "Backup saved on this device."}).waitFor();
  await page.waitForFunction(() => !document.getElementById("backup-now").disabled);
  return created.name;
}

async function openRestoreDialog(page, name) {
  await openBackupPanel(page);
  const listed = (await backups(page)).backups;
  const index = listed.findIndex(item => item.name === name);
  assert.ok(index >= 0, `Backup ${name} should be listed`);
  const rows = page.locator("#backup-list > li");
  await rows.first().waitFor();
  assert.equal(await rows.count(), listed.length);
  const row = rows.nth(index);
  const label = (await row.locator("div").innerText()).trim();
  const button = row.getByRole("button", {name: /^Restore /});
  assert.equal(await button.count(), 1, "Each backup needs one named Restore button.");
  assert.equal(await button.getAttribute("aria-label"), "Restore " + label);
  await button.click();
  const dialog = page.getByRole("dialog", {name: "Restore this backup?"});
  await dialog.waitFor({state: "visible"});
  assert.equal((await page.locator("#restore-name").innerText()).trim(), label);
  return {dialog, label};
}

async function injectAxe(page) {
  await page.evaluate(fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8"));
}

async function assertRestoreDialogAccessible(page) {
  const violations = await page.evaluate(async () => {
    const dialog = document.getElementById("restore-dialog");
    await Promise.all(dialog.getAnimations().map(animation => animation.finished));
    const result = await axe.run(dialog, {
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
    });
    return result.violations.map(item => [
      item.id, item.nodes.map(node => node.target).slice(0, 4),
    ]);
  });
  assert.deepEqual(violations, []);
}

async function activeFocus(page) {
  return page.evaluate(() => {
    const dialog = document.getElementById("restore-dialog");
    const active = document.activeElement;
    const tag = active ? active.tagName : "";
    const id = active && active.id ? active.id : "";
    const inDialog = Boolean(active && dialog.contains(active));
    const browserTransit = !active || active === document.body ||
      active === document.documentElement;
    return {
      open: dialog.open,
      id,
      tag,
      inDialog,
      browserTransit,
      background: Boolean(active && !inDialog && !browserTransit),
    };
  });
}

function assertModalFocusBoundary(step) {
  const target = step.tag + (step.id ? "#" + step.id : "");
  assert.equal(step.open, true, "Restore dialog closed during keyboard navigation.");
  assert.equal(
    step.background,
    false,
    `Keyboard focus reached a background control: ${target}`,
  );
  assert.ok(
    step.inDialog || step.browserTransit,
    `Keyboard focus left the modal dialog for an unexpected target: ${target}`,
  );
}

async function pressUntilDialogControl(page, key, presses = 4) {
  for (let attempt = 0; attempt < presses; attempt += 1) {
    await page.keyboard.press(key);
    const focus = await activeFocus(page);
    assertModalFocusBoundary(focus);
    if (focus.inDialog) {
      assert.ok(
        focus.id === "cancel-restore" || focus.id === "confirm-restore",
        `Unexpected control in restore dialog: #${focus.id}`,
      );
      return focus;
    }
  }
  assert.fail(`${key} did not return focus to the restore dialog controls.`);
}

(async () => {
  const python = resolvePython();
  const outputRoot = path.resolve(process.env.PATCHCUE_TASK_OUTPUT || os.tmpdir());
  fs.mkdirSync(outputRoot, {recursive: true});
  const workspace = fs.mkdtempSync(path.join(outputRoot, "patchcue-backup-browser-"));
  const dbPath = path.join(workspace, "news.sqlite3");
  const legacyPath = path.join(workspace, "backups", LEGACY_NAME);
  const profile = path.join(workspace, "profile");
  fs.mkdirSync(profile, {recursive: true});
  for (const name of ["local", "roaming", "xdg"]) {
    fs.mkdirSync(path.join(profile, name), {recursive: true});
  }
  const tempDir = path.join(workspace, "tmp");
  fs.mkdirSync(tempDir, {recursive: true});
  const token = randomUUID().slice(0, 8);
  const instance = randomUUID();
  const legacyNote = `Synthetic legacy note ${token}`;
  const legacyExplore = 1;
  const legacyStoryId = "c".repeat(24);
  const env = {
    ...process.env,
    LOCALAPPDATA: path.join(profile, "local"),
    APPDATA: path.join(profile, "roaming"),
    USERPROFILE: profile,
    HOME: profile,
    XDG_DATA_HOME: path.join(profile, "xdg"),
    TEMP: tempDir,
    TMP: tempDir,
    PATCHCUE_INSTANCE: instance,
  };
  let server = null;
  let browser = null;
  try {
    const seed = spawnSync(
      python.command,
      [...python.prefix, "-B", "-X", "utf8", "-c", SEED_SCRIPT,
        dbPath, legacyPath, token],
      {cwd: REPO_ROOT, env, encoding: "utf8", timeout: 60000, windowsHide: true},
    );
    if (seed.error) throw seed.error;
    assert.equal(seed.status, 0, seed.stderr || seed.stdout);
    const started = await startApp(python, dbPath, env);
    server = started.child;
    assert.notEqual(started.port, 8765);
    const baseUrl = `http://127.0.0.1:${started.port}`;
    appUrl = baseUrl + "/desktop";
    await waitHealthy(baseUrl, instance);
    browser = await chromium.launch({
      headless: true,
      args: ["--disable-background-networking", "--disable-component-update", "--no-first-run"],
    });
    const context = await browser.newContext({viewport: {width: 364, height: 900}});
    const externalRequests = [];
    await context.route("**/*", route => {
      const url = route.request().url();
      if (url === baseUrl || url.startsWith(baseUrl + "/")) return route.continue();
      externalRequests.push(url);
      return route.abort();
    });
    const errors = [];
    const a = await context.newPage();
    const b = await context.newPage();
    observe(a, "window A", errors);
    observe(b, "window B", errors);

    await load(a);
    await load(b);
    const initial = await issue(a);
    assert.equal(
      initial.connections.length, 0,
      "Use a disposable database without connected assistants.",
    );

    const noteBase = `Synthetic base note ${token}`;
    const noteB = `Synthetic stale draft ${token}`;
    const notePost = `Synthetic note before restore ${token}`;
    const keywordBase = `synthetic${token}`;
    const keywordChanged = `changed${token}`;
    const keywordDraft = `draft${token}`;

    await saveNote(a, noteBase);
    assert.equal((await issue(a)).note, noteBase);

    const baseExplore = initial.prefs.explore === 2 ? 3 : 2;
    await openSettings(a);
    await setExplore(a, baseExplore);
    await openKeywords(a);
    await a.locator("#keywords").fill(keywordBase);
    const baseSnapshot = await submitSettings(a, 200);
    assert.equal(baseSnapshot.prefs.explore, baseExplore);
    assert.deepEqual(baseSnapshot.prefs.keywords, [keywordBase]);
    await a.locator("#preferences").waitFor({state: "hidden"});

    const backupName = await createBackup(a);
    assert.ok((await backups(a)).backups.some(item => item.name === backupName));
    await closePreferences(a);

    // Window B still holds the old note. Its save must not overwrite window A's note.
    await b.locator("#personal-note").fill(noteB);
    const notePending = b.waitForResponse(response =>
      response.url().endsWith("/api/note") && response.request().method() === "POST");
    await b.locator("#save-note").click();
    const noteConflict = await notePending;
    assert.equal(noteConflict.status(), 400);
    const noteMessage = "This note changed in another window. Copy your draft before reloading.";
    assert.deepEqual(await noteConflict.json(), {error: noteMessage});
    await b.locator("#note-status").filter({hasText: noteMessage}).waitFor();
    assert.equal(await b.locator("#personal-note").inputValue(), noteB);
    assert.equal((await issue(b)).note, noteBase);

    // The unsaved draft survives a reload in this tab.
    await b.reload();
    await waitReady(b);
    await b.locator("#note-status").filter({hasText: "Draft restored"}).waitFor();
    assert.equal(await b.locator("#personal-note").inputValue(), noteB);

    // Restoring is guarded locally while that draft is unsaved.
    const blocked = await openRestoreDialog(b, backupName);
    const beforeBlockedBackups = (await backups(b)).backups;
    let restoreRequests = 0;
    const countRestore = request => {
      if (request.method() === "POST" && request.url().endsWith("/api/restore")) {
        restoreRequests += 1;
      }
    };
    b.on("request", countRestore);
    await blocked.dialog.getByRole("button", {name: "Restore", exact: true}).click();
    const draftGuard = blocked.dialog.getByRole("alert");
    await draftGuard.waitFor({state: "visible"});
    assert.equal((await draftGuard.innerText()).trim(), "Save your draft before restoring.");
    assert.ok(await blocked.dialog.evaluate(dialog => dialog.open));
    b.off("request", countRestore);
    assert.equal(restoreRequests, 0);
    assert.deepEqual((await backups(b)).backups, beforeBlockedBackups);
    assert.equal((await issue(b)).note, noteBase);
    assert.equal((await issue(b)).prefs.explore, baseExplore);
    await blocked.dialog.getByRole("button", {name: "Cancel", exact: true}).click();
    await blocked.dialog.waitFor({state: "hidden"});
    await b.locator("#preferences").waitFor({state: "visible"});
    await closePreferences(b);

    await b.evaluate(() => sessionStorage.removeItem("patchcue.note.draft"));
    await b.reload();
    await waitReady(b);
    await b.waitForFunction(text =>
      document.getElementById("personal-note").value === text &&
      document.getElementById("note-status").textContent === "Only on this device", noteBase);

    // Window B opens settings, then window A changes them. B's stale save is rejected.
    await openSettings(b);
    const changedExplore = baseExplore === 0 ? 1 : 0;
    await openSettings(a);
    await setExplore(a, changedExplore);
    await openKeywords(a);
    await a.locator("#keywords").fill(keywordChanged);
    const changedSnapshot = await submitSettings(a, 200);
    assert.equal(changedSnapshot.prefs.explore, changedExplore);
    assert.deepEqual(changedSnapshot.prefs.keywords, [keywordChanged]);
    await a.locator("#preferences").waitFor({state: "hidden"});

    const conflictExplore = changedExplore === 1 ? 2 : 1;
    await setExplore(b, conflictExplore);
    await openKeywords(b);
    await b.locator("#keywords").fill(keywordDraft);
    const settingsConflict = await submitSettings(b, 400);
    const conflictMessage = "Settings changed in another window. Reopen settings to review them.";
    assert.deepEqual(settingsConflict, {error: conflictMessage});
    await b.locator("#settings-error").filter({hasText: conflictMessage}).waitFor();
    assert.ok(await b.locator("#preferences").evaluate(dialog => dialog.open));
    const afterConflict = await issue(b);
    assert.equal(afterConflict.prefs.explore, changedExplore);
    assert.deepEqual(afterConflict.prefs.keywords, [keywordChanged]);
    await closePreferences(b);

    await saveNote(a, notePost);
    assert.equal((await issue(a)).note, notePost);

    // Reloading window B shows the mutated state that the pending restore will roll back.
    await b.reload();
    await waitReady(b);
    const bChanged = await issue(b);
    assert.equal(bChanged.note, notePost);
    assert.equal(bChanged.prefs.explore, changedExplore);
    assert.deepEqual(bChanged.prefs.keywords, [keywordChanged]);
    assert.equal(await b.locator("#personal-note").inputValue(), notePost);

    const beforeRestore = (await backups(a)).backups;
    await injectAxe(a);
    const firstDialog = await openRestoreDialog(a, backupName);
    const dialog = firstDialog.dialog;
    assert.equal(await dialog.getAttribute("aria-labelledby"), "restore-title");
    assert.equal((await a.locator("#restore-title").innerText()).trim(), "Restore this backup?");
    assert.equal(await dialog.getByRole("button", {name: "Cancel", exact: true}).count(), 1);
    assert.equal(await dialog.getByRole("button", {name: "Restore", exact: true}).count(), 1);
    assert.ok(await dialog.evaluate(node => node.open));
    assert.equal(await a.evaluate(() =>
      document.getElementById("restore-dialog").contains(document.activeElement)), true);
    assert.equal(await a.evaluate(() => document.activeElement.id), "cancel-restore");
    await assertRestoreDialogAccessible(a);

    // Escape and Cancel both dismiss the confirmation without restoring or snapshotting.
    await a.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    assert.ok(await a.locator("#preferences").evaluate(node => node.open));
    assert.deepEqual((await backups(a)).backups, beforeRestore);
    assert.equal((await issue(a)).note, notePost);
    assert.equal((await issue(a)).prefs.explore, changedExplore);

    const secondDialog = await openRestoreDialog(a, backupName);
    assert.equal(await a.evaluate(() => document.activeElement.id), "cancel-restore");
    await a.keyboard.press("Tab");
    assert.equal(await a.evaluate(() => document.activeElement.id), "confirm-restore");
    // At the native modal boundary Chromium can move focus into browser chrome
    // (reported as body/html in headless). It must never reach a background
    // control, and Tab/Shift-Tab must bring focus back to the dialog buttons.
    await a.keyboard.press("Tab");
    const forwardBoundary = await activeFocus(a);
    assertModalFocusBoundary(forwardBoundary);
    const forwardReturn = forwardBoundary.id === "cancel-restore"
      ? forwardBoundary : await pressUntilDialogControl(a, "Tab");
    assert.equal(forwardReturn.id, "cancel-restore");

    await a.keyboard.press("Shift+Tab");
    const backwardBoundary = await activeFocus(a);
    assertModalFocusBoundary(backwardBoundary);
    const backwardReturn = backwardBoundary.id === "confirm-restore"
      ? backwardBoundary : await pressUntilDialogControl(a, "Shift+Tab");
    assert.equal(backwardReturn.id, "confirm-restore");

    await secondDialog.dialog.getByRole("button", {name: "Cancel", exact: true}).click();
    await secondDialog.dialog.waitFor({state: "hidden"});
    assert.ok(await a.locator("#preferences").evaluate(node => node.open));
    assert.deepEqual((await backups(a)).backups, beforeRestore);

    const finalDialog = await openRestoreDialog(a, backupName);
    const restorePending = a.waitForResponse(response =>
      response.url().endsWith("/api/restore") && response.request().method() === "POST");
    await finalDialog.dialog.getByRole("button", {name: "Restore", exact: true}).click();
    const restoreResponse = await restorePending;
    assert.equal(restoreResponse.status(), 200);
    const restored = await restoreResponse.json();
    assert.equal(restored.note, noteBase);
    assert.equal(restored.prefs.explore, baseExplore);
    assert.deepEqual(restored.prefs.keywords, [keywordBase]);
    await finalDialog.dialog.waitFor({state: "hidden"});
    await a.locator("#preferences").waitFor({state: "hidden"});
    const restoredNotice = "Backup restored. A copy of your previous data is available in Settings.";
    await a.locator("#notice").filter({hasText: restoredNotice}).waitFor({state: "visible"});
    await a.waitForFunction(text =>
      document.getElementById("personal-note").value === text, noteBase);

    const afterRestore = (await backups(a)).backups;
    assert.equal(afterRestore.length, beforeRestore.length + 1);
    const newNames = afterRestore.map(item => item.name)
      .filter(name => !beforeRestore.some(item => item.name === name));
    assert.equal(newNames.length, 1);
    assert.match(newNames[0], /^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$/);

    await openSettings(a);
    assert.equal(await a.locator("#explore").inputValue(), String(baseExplore));
    await openKeywords(a);
    assert.equal(await a.locator("#keywords").inputValue(), keywordBase);
    await closePreferences(a);

    await b.reload();
    await waitReady(b);
    const bRestored = await issue(b);
    assert.equal(bRestored.note, noteBase);
    assert.equal(bRestored.prefs.explore, baseExplore);
    assert.deepEqual(bRestored.prefs.keywords, [keywordBase]);
    assert.equal(await b.locator("#personal-note").inputValue(), noteBase);

    // The schema-1 pre-install backup must also restore and migrate through the UI.
    const beforeLegacy = (await backups(a)).backups;
    const legacyDialog = await openRestoreDialog(a, LEGACY_NAME);
    const legacyPending = a.waitForResponse(response =>
      response.url().endsWith("/api/restore") && response.request().method() === "POST");
    await legacyDialog.dialog.getByRole("button", {name: "Restore", exact: true}).click();
    const legacyResponse = await legacyPending;
    assert.equal(legacyResponse.status(), 200);
    const legacyRestored = await legacyResponse.json();
    assert.equal(legacyRestored.note, legacyNote);
    assert.equal(legacyRestored.prefs.explore, legacyExplore);
    assert.equal(legacyRestored.saved.length, 1);
    assert.equal(legacyRestored.saved[0].id, legacyStoryId);
    await legacyDialog.dialog.waitFor({state: "hidden"});
    await a.locator("#preferences").waitFor({state: "hidden"});
    await a.waitForFunction(text =>
      document.getElementById("personal-note").value === text, legacyNote);
    const legacySearch = await a.evaluate(async query => {
      const response = await fetch("/api/search", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({query}),
      });
      return response.json();
    }, token);
    assert.equal(legacySearch.results.length, 1);
    assert.equal(legacySearch.results[0].id, legacyStoryId);
    const afterLegacy = (await backups(a)).backups;
    assert.equal(afterLegacy.length, beforeLegacy.length + 1);
    const legacySafetyNames = afterLegacy.map(item => item.name)
      .filter(name => !beforeLegacy.some(item => item.name === name));
    assert.equal(legacySafetyNames.length, 1);
    assert.match(legacySafetyNames[0], /^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$/);
    assert.ok(afterLegacy.some(item => item.name === LEGACY_NAME));

    await b.reload();
    await waitReady(b);
    const bLegacy = await issue(b);
    assert.equal(bLegacy.note, legacyNote);
    assert.equal(bLegacy.prefs.explore, legacyExplore);
    assert.equal(await b.locator("#personal-note").inputValue(), legacyNote);
    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);

    const resultPath = path.join(outputRoot, "backup-reader-result.json");
    fs.writeFileSync(resultPath, JSON.stringify({
      url: baseUrl,
      backup: backupName,
      safetySnapshot: newNames[0],
      legacyBackup: LEGACY_NAME,
      legacySafetySnapshot: legacySafetyNames[0],
      legacySavedId: legacyStoryId,
    }, null, 2));
    console.log("Backup", backupName, "created.");
    console.log(
      "Two-window conflicts, draft guard, accessible restore confirmation, and recovery passed.",
    );
    console.log("Safety snapshot", newNames[0], "listed by the backup API.");
    console.log("Legacy schema-1 backup migrated with safety snapshot", legacySafetyNames[0] + ".");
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
