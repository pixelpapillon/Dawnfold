"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium, webkit} = require("playwright-core");

const reader = pathToFileURL(path.join(__dirname, "../platforms/mobile/reader.htm")).href;
const archive = "dawnfold.portable.archive.v1";
const legacy = "dawnfold.portable.edition.v1";

function edition(day, title) {
  return {
    schema: 1, day, note: "private-canary", stories: [{
      id: day, title, summary: "A synthetic portable edition.",
      url: "https://example.invalid/story", source: "Example newspaper", at: 1798500000,
      kind: "article", project: "private-canary",
    }],
  };
}

async function chooseFile(page, value) {
  await page.locator("#edition-file").setInputFiles({
    name: "edition.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(value)),
  });
}

async function check(engine, options) {
  const browser = await engine.launch(options);
  try {
    const context = await browser.newContext({
      offline: true, isMobile: true, hasTouch: true, viewport: {width: 320, height: 620},
    });
    const page = await context.newPage();
    const remote = [];
    context.on("request", request => {
      if (!request.url().startsWith("file:")) remote.push(request.url());
    });
    await page.goto(reader);
    await page.evaluate(([key, value]) => localStorage.setItem(key, JSON.stringify(value)), [
      legacy, edition("2026-12-25", "First edition"),
    ]);
    await page.reload();
    await page.getByRole("heading", {name: "First edition"}).waitFor();
    assert.equal(await page.locator("#refresh-edition").isVisible(), false);

    const otherTab = await context.newPage();
    await otherTab.goto(reader);
    const longTitle = "𠮷".repeat(500);
    await chooseFile(otherTab, edition("2026-12-27", longTitle));
    await otherTab.getByRole("heading", {name: longTitle, exact: true}).waitFor();
    await chooseFile(page, edition("2026-12-26", "Second edition"));
    await page.getByRole("heading", {name: "Second edition"}).waitFor();

    const stored = await page.evaluate(key => JSON.parse(localStorage.getItem(key)), archive);
    assert.deepEqual(stored.map(row => row.day), ["2026-12-27", "2026-12-26", "2026-12-25"]);
    assert.equal(JSON.stringify(stored).includes("private-canary"), false);
    assert.equal(await page.evaluate(key => localStorage.getItem(key), legacy), null);
    await page.reload();
    await page.getByRole("heading", {name: longTitle, exact: true}).waitFor();
    await page.locator("#edition-library summary").click();
    await page.getByRole("button", {name: "Dec 25, 2026"}).click();
    await page.getByRole("heading", {name: "First edition"}).waitFor();

    const invalid = edition("2026-12-24", "Invalid");
    invalid.stories[0].url = "https://example.invalid/\\unsafe";
    await chooseFile(page, invalid);
    await page.getByRole("alert").waitFor();
    assert.equal(await page.getByRole("heading", {name: "First edition"}).isVisible(), true);
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    const fits = await page.evaluate(() =>
      document.documentElement.scrollWidth === document.documentElement.clientWidth &&
      document.querySelector(".original").getBoundingClientRect().height >= 44);
    assert.equal(fits, true);
    assert.deepEqual(remote, []);
    console.log(`PASS ${engine.name()}: offline import, migration, archive merge, malformed data, narrow layout`);
  } finally {
    await browser.close();
  }
}

async function main() {
  const channel = process.env.PATCHCUE_CHROMIUM_CHANNEL;
  await check(chromium, channel ? {channel} : {});
  await check(webkit, {});
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
