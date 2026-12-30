// Run against a disposable Dawnfold service with a six-story synthetic edition.
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");

const origin = process.env.DAWNFOLD_QA_ORIGIN || "http://127.0.0.1:18765";
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin) || new URL(origin).port === "8765")
  throw new Error("Use a disposable loopback reader on a dedicated port.");
const themes = ["receipt", "editorial", "terminal", "quiet", "workspace"];
const sizes = ["small", "standard", "large"];
const dimensions = [{width: 280, height: 420}, {width: 364, height: 500}, {width: 500, height: 780}];

async function paper(page, path = "/desktop") {
  await page.goto(origin + path);
  await page.locator("#settings:enabled").waitFor();
  assert.equal(await page.locator("#stories .story").count(), 6);
}

(async () => {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext();
    await context.addInitScript(() => {
      window.dawnfoldWindows = true;
      window.dawnfoldBridge = new EventTarget();
      window.dawnfoldBridge.messages = [];
      window.dawnfoldBridge.postMessage = message => window.dawnfoldBridge.messages.push(message);
      (window.chrome ||= {}).webview = window.dawnfoldBridge;
    });
    const page = await context.newPage();
    const posts = [];
    page.on("request", request => { if (request.method() === "POST") posts.push(request.url()); });
    await paper(page);
    assert.equal(await page.evaluate(() => window.chrome?.webview === window.dawnfoldBridge), true);
    await page.locator("#welcome-dialog[open]").waitFor({timeout: 5000});
    await page.locator("#welcome-project").click();
    await page.locator("#choose-project").click();
    assert.deepEqual(await page.evaluate(() => window.dawnfoldBridge.messages), ["choose-project"]);
    await page.evaluate(() => window.dawnfoldBridge.dispatchEvent(new MessageEvent("message", {
      data: {type: "project-folder", path: "C:\\Fixture\\QA 中文"}
    })));
    assert.equal(await page.locator("#assistant-folder").inputValue(), "C:\\Fixture\\QA 中文");
    assert.equal(await page.locator("#connect-assistant").isEnabled(), false);
    await page.keyboard.press("Escape");
    await page.locator("#preferences").waitFor({state: "hidden"});
    await page.keyboard.press("Escape");
    assert.deepEqual(await page.evaluate(() => window.dawnfoldBridge.messages), ["choose-project", "collapse"]);
    await paper(page);
    assert.equal(await page.locator("#welcome-dialog").isVisible(), false);
    await page.evaluate(() => localStorage.removeItem("patchcue.windowsWelcome"));
    await paper(page);
    await page.locator("#welcome-model").click();
    await page.locator("#reading-model-dialog[open]").waitFor();
    assert.equal(await page.locator("#reading-provider").inputValue(), "off");
    assert.deepEqual(posts, []);
    await context.close();

    const browserPage = await browser.newPage();
    await paper(browserPage, "/");
    assert.equal(await browserPage.locator("#welcome-dialog").isVisible(), false);
    assert.equal(await browserPage.locator("#choose-project").isVisible(), false);
    await browserPage.addInitScript(({theme, size}) => {
      localStorage.setItem("patchcue.appearance", theme);
      localStorage.setItem("patchcue.fontSize", size);
    }, {theme: "receipt", size: "standard"});
    let cases = 0;
    for (const theme of themes) {
      for (const size of sizes) {
        for (const viewport of dimensions) {
          await browserPage.setViewportSize(viewport);
          await paper(browserPage);
          await browserPage.evaluate(({theme, size}) => {
            document.documentElement.dataset.style = theme;
            document.documentElement.dataset.fontSize = size;
          }, {theme, size});
          assert(await browserPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
          await browserPage.locator("#settings").click();
          const save = browserPage.locator("#preferences button[type=submit]");
          await save.scrollIntoViewIfNeeded();
          assert(await save.isVisible() && await save.isEnabled());
          await browserPage.keyboard.press("Escape");
          assert.equal(await browserPage.locator("#preferences").isVisible(), false);
          cases++;
        }
      }
    }
    console.log("First launch, both opt-in routes, path-only picker bridge, quiet defaults and browser scope passed.");
    console.log("Desktop web layout: " + cases + " theme, text size and viewport combinations passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
