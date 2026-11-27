// Drive the regular Folio file list and preserve version-bound evidence for scoring.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createHash } = require("node:crypto");

async function main() {
  const url = process.env.DESK_URL || "http://127.0.0.1:8371";
  const file = process.argv[2];
  const dir = process.env.DESK_REPORT_DIR;
  if (!file || !dir) throw Error("Specify a video path and DESK_REPORT_DIR");
  fs.mkdirSync(dir, { recursive: true });
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
  });
  const page = await browser.newPage({
    viewport: { width: 1100, height: 850 },
  });
  try {
    await page.goto(url);
    await page.waitForFunction(
      () => document.getElementById("total").textContent !== "—",
      null,
      { timeout: 90000 },
    );
    const name = path.basename(file);
    const row = page.locator("#rows tr").filter({ hasText: name });
    if (!(await row.count())) {
      const waitUpload = page.waitForResponse(
        (r) => r.request().method() === "PUT",
        { timeout: 120000 },
      );
      await page.locator("#picker").setInputFiles(file);
      const put = await waitUpload;
      assert.equal(put.status(), 200);
      console.log("Graphon PUT", put.status());
    }
    await row.getByText("已索引", { exact: true }).waitFor({ timeout: 420000 });
    const versioned = new URL(
      await row
        .getByRole("link", { name: "下载 " + name })
        .getAttribute("href"),
      url,
    );
    const original = await page.request.get(versioned.href);
    assert.equal(original.status(), 200);
    const sha = (b) => createHash("sha256").update(b).digest("hex");
    const digest = sha(fs.readFileSync(file));
    assert.equal(sha(await original.body()), digest);
    const waitResult = page.waitForResponse(
      (r) => r.url().endsWith("/api/people"),
      { timeout: 240000 },
    );
    await row.getByRole("button", { name: "出镜人物" }).click();
    const response = await waitResult;
    const data = await response.json();
    assert.equal(response.status(), 200, JSON.stringify(data.detail));
    assert.equal(data.version, versioned.searchParams.get("version"));
    assert.equal(data.key, versioned.searchParams.get("key"));
    const panel = page.locator("#people");
    await panel.getByRole("link", { name: "下载此次分析的原件" }).waitFor();
    assert.equal(await panel.locator("details").count(), data.events.length);
    for (const [i, event] of data.events.entries()) {
      const details = panel.locator("details").nth(i);
      await details.locator("summary").click();
      const img = details.locator("img");
      assert.ok(
        await img.evaluate(async (el) => {
          await el.decode();
          return el.naturalWidth > 0;
        }),
      );
      event.evidence = "frame-" + String(i + 1).padStart(2, "0") + ".jpg";
      fs.writeFileSync(
        path.join(dir, event.evidence),
        Buffer.from(event.jpeg, "base64"),
      );
      delete event.jpeg;
    }
    await page.screenshot({
      path: path.join(dir, "people.png"),
      fullPage: true,
    });
    const result = {
      ...data,
      sha256: digest,
      index: "ready",
      url,
      finished: new Date().toISOString(),
    };
    fs.writeFileSync(
      path.join(dir, "observations.json"),
      JSON.stringify(result, null, 2),
    );
    console.log(
      "Validated",
      data.events.length,
      "events on version",
      data.version,
    );
  } catch (err) {
    await page
      .screenshot({ path: path.join(dir, "failure.png") })
      .catch(() => {});
    const notice = await page
      .locator("#notice")
      .textContent()
      .catch(() => "");
    const uploads = await page
      .locator("#uploads")
      .textContent()
      .catch(() => "");
    console.error("Folio", notice, uploads);
    throw err;
  } finally {
    await browser.close();
  }
}
main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
