// Exercises the actual sidebar against a disposable Dawnfold service.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const { chromium, webkit } = require("playwright-core");
const path = require("node:path");

async function start() {
  const child = spawn(process.env.DAWNFOLD_TEST_PYTHON || "python3",
    [path.join(__dirname, "vnext_reader_fixture.py"), "model"], {stdio: ["ignore", "pipe", "inherit"]});
  const lines = createInterface({input: child.stdout});
  const port = await new Promise((resolve, reject) => {
    lines.once("line", resolve);
    child.once("error", reject);
    child.once("exit", (code) => reject(new Error("Fixture exited: " + code)));
  });
  assert.match(port, /^\d+$/);
  return {child, origin: "http://127.0.0.1:" + port};
}

async function openComparison(page) {
  await page.locator(".story").filter({hasText: "A railway returns to the coast"})
    .locator('[data-action="options"]').click();
  await page.locator("#compare-evidence").click();
  await page.locator(".report-article").first().waitFor();
}

async function check(engine, origin) {
  const browser = await engine.launch();
  try {
    const page = await browser.newPage({viewport: {width: 320, height: 450}, reducedMotion: "reduce"});
    const errors = [];
    const calls = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("request", (request) => calls.push(new URL(request.url()).pathname));
    await page.addInitScript(() => localStorage.setItem("patchcue.macWelcome", "seen"));
    await page.goto(origin + "/desktop");
    if (await page.locator("#welcome-dialog").isVisible()) await page.keyboard.press("Escape");
    await page.locator(".story").nth(5).waitFor();
    assert.equal(await page.locator(".story").count(), 6);
    await openComparison(page);
    const evidence = page.locator("#evidence-local");
    assert.match(await evidence.textContent(), /suspended between all six towns/);
    assert.match(await evidence.textContent(), /links six towns again/);
    assert.equal(await page.locator("#evidence-footer").isHidden(), true);
    assert.equal(calls.filter((name) => name === "/api/evidence-run").length, 0);
    assert.ok(await page.locator(".report-pair blockquote").first().isVisible());
    assert.equal(await evidence.locator("mark").count(), 4);
    assert.equal(await evidence.getByText("Six trains run daily.", {exact: true}).count(), 1);
    await page.keyboard.press("Escape");

    // Reset to Off after each engine so both verify the local-first path.
    const configure = (provider, model, previous) => page.evaluate(async (payload) => {
      const response = await fetch("/api/model", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(await response.text());
    }, {operation: "save", profile: {provider, model, language: "en"}, previous});
    await configure("ollama", "local-fixture", {provider: "off", model: "", language: "en"});
    try {
      await page.setViewportSize({width: 390, height: 620});
      await openComparison(page);
      await page.locator("#prepare-evidence").click();
      await page.locator("#run-evidence").waitFor();
      assert.equal(calls.filter((name) => name === "/api/evidence-run").length, 0);
      assert.match(await page.locator("#report-review-note").textContent(), /Ollama · local-fixture/);
      assert.match(await page.locator("#evidence-preview-list").textContent(), /suspended between all six towns/);
      assert.equal(await evidence.isHidden(), true);
      await page.setViewportSize({width: 320, height: 620});
      const excerpts = await page.locator("#evidence-preview-list").boundingBox();
      const button = await page.locator("#run-evidence").boundingBox();
      assert.ok(excerpts.y + excerpts.height <= button.y);
      assert.ok(button.y + button.height <= 620);
      await Promise.all([
        page.waitForRequest((request) => new URL(request.url()).pathname === "/api/evidence-cancel"),
        page.locator("#cancel-evidence").click(),
      ]);
      assert.equal(await evidence.isVisible(), true);
      await page.locator("#prepare-evidence").click();
      await page.locator("#run-evidence").click();
      await page.getByText("Evidence selected by the model", {exact: true}).waitFor();
      assert.match(await page.locator("#evidence-preview-list").textContent(), /links six towns again/);
      const sourceLinks = page.locator("#evidence-preview-list a");
      assert.equal(await sourceLinks.count(), 2);
      assert.equal(await sourceLinks.first().getAttribute("aria-label"), "Open original · Coastal railway remained closed");
      assert.equal(await sourceLinks.first().getAttribute("href"), "https://example.invalid/dawnfold/rail-earlier");
      assert.equal(await sourceLinks.last().getAttribute("aria-label"), "Open original · A railway returns to the coast");
      assert.equal(await sourceLinks.last().getAttribute("href"), "https://example.invalid/dawnfold/2");
      assert.equal(await evidence.isVisible(), true);
      assert.equal(calls.filter((name) => name === "/api/evidence-run").length, 1);
    } finally {
      await configure("off", "", {provider: "ollama", model: "local-fixture", language: "en"});
    }
    assert.deepEqual(errors, []);
    console.log(engine.name() + " passed native panel rendering, preview and cancellation");
  } finally {
    await browser.close();
  }
}

(async () => {
  const fixture = await start();
  try {
    for (const engine of [chromium, webkit]) await check(engine, fixture.origin);
  } finally {
    fixture.child.kill();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
