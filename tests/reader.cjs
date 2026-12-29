// Run against a disposable PatchCue news database on port 8783.
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const memo = "Private memo " + require("node:crypto").randomUUID();
const output = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "patchcue-screens-"));
(async () => {
 const browser = await chromium.launch({headless:true});
 const page = await browser.newPage({viewport:{width:364,height:820}});
 const errors = [];
 page.on("pageerror",e=>errors.push(e.message));
 page.setDefaultTimeout(10000);
 try {
  await page.goto("http://127.0.0.1:8783/desktop");
  await page.locator(".story").first().waitFor({timeout:35000});
  await page.locator("#refresh:enabled").waitFor({timeout:35000});
  const state = await page.evaluate(async()=>(await fetch("/api/issue")).json());
  assert.equal(state.connections.length, 0, "Use a disposable database without connected assistants.");
  console.log("Sources",Object.values(state.health).filter(h=>h.status==="ok").length,"stories",state.issue.length);

  const axe = async () => {
     const violations = await page.evaluate(async () => {
       const result = await axe.run(document, {runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]});
       return result.violations.map(v => [v.id, v.nodes.map(n => n.target).slice(0, 4)]);
     });
     assert.deepEqual(violations, []);
  };
  await page.evaluate(fs.readFileSync(require.resolve("axe-core/axe.min.js"),"utf8"));
  await axe();
  for (const width of [280,300,320,364,420,768]) {
    await page.setViewportSize({width,height:820});
    const dims = await page.evaluate(()=>[document.documentElement.clientWidth,document.documentElement.scrollWidth]);
    assert.equal(dims[0],dims[1]);
    await page.locator("#settings").click();
    if (!await page.locator("#assistant-settings").evaluate(d=>d.open)) await page.locator("#assistant-settings summary").click();
    const dialog = await page.locator("#preferences").evaluate(d=>[d.clientWidth,d.scrollWidth]);
    assert.equal(dialog[0],dialog[1]);
    if (width===364) {
      await page.locator("#preferences").evaluate(dialog => Promise.all(
        dialog.getAnimations().map(animation => animation.finished)
      ));
      await axe();
    }
    await page.keyboard.press("Escape");
    if (width===364) await page.locator(".print-brand").click();
    if (width===364) await page.screenshot({path:path.join(output,"patchcue-daily-reader.png")});
    console.log("Width",width,"passed");
  }
  await page.setViewportSize({width:364,height:820});
  const selected = state.issue.map(story => story.title.match(/[A-Za-z]{5,}/)).find(Boolean)[0];
  await page.locator("#settings").click();
  await page.locator("#keyword-settings summary").click();
  await page.locator("#keywords").fill(Array(13).fill("Test").join("\n"));
  await page.locator("#apply-settings").click();
  assert.ok(await page.locator("#keywords").evaluate(e=>!e.validity.valid));
  await page.locator("#keywords").fill(selected);
  await page.locator("#apply-settings").click();
  await page.locator("#preferences").waitFor({state:"hidden"});
  await page.locator(".reason").first().filter({hasText:selected}).waitFor();
  await page.reload();
  await page.locator(".reason").first().filter({hasText:selected}).waitFor();
  console.log("Keyword", selected, "prioritized and retained.");
  await page.locator("#settings").click();
  if (!await page.locator("#keywords").isVisible()) await page.locator("#keyword-settings summary").click();
  await page.locator("#keywords").fill("");
  await page.locator("#apply-settings").click();
  await page.locator("#preferences").waitFor({state:"hidden"});
  const first=page.locator(".story").first();
  const id=await first.getAttribute("data-id");
  const chosen=page.locator('[data-id="'+id+'"]');
  const options=chosen.locator('[data-action="options"]');
  await options.click();
  await page.locator("#mark-reading").click();
  await page.locator(".has-read").first().waitFor();
  await page.reload();
  await page.locator(".has-read").first().waitFor();
  await options.click();
  await page.locator("#mark-reading").click();
  await page.locator(".has-read").first().waitFor({state:"detached"});
  await options.click();
  await page.locator("#less-topic").click();
  await page.getByText(/Showing less/).waitFor();
  await page.locator("#settings").click();
  await page.locator("#reduced-topics button").first().click();
  await page.locator("#reduced-topics button").first().waitFor({state:"detached"});
  await page.keyboard.press("Escape");
  await chosen.locator('[data-action="hide"]').click();
  await page.locator("#skipped-stories summary").click();
  await page.locator("#skipped-list button").first().click();
  await chosen.waitFor();
  await page.locator("#personal-note").fill(memo);
  await page.reload();
  await page.waitForFunction(text=>document.querySelector("#personal-note").value===text, memo);
  await page.locator("#save-note").click();
  await page.getByText("Saved on this device").waitFor();
  const pending=page.waitForEvent("download");
  await page.locator("#export-edition").click();
  const dl=await pending;
  const filename=path.join(output,"patchcue-offline-edition.html");
  await dl.saveAs(filename);
  const body=fs.readFileSync(filename,"utf8");
  assert.ok(!body.includes(memo) && !body.includes("Why this story") && !body.includes("127.0.0.1"));
  const phone=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,offline:true});
  await phone.goto(require("node:url").pathToFileURL(filename).href);
  assert.equal(await phone.locator("article").count(),state.issue.length);
  assert.equal(await phone.evaluate(()=>document.documentElement.scrollWidth),390);
  await phone.screenshot({path:path.join(output,"patchcue-phone-offline.png")});
  console.log("Screenshots", output);
  console.log("Offline edition", body.length, "chars. Read, reset, skip, restore, draft recovery passed.");
  assert.deepEqual(errors,[]);
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
