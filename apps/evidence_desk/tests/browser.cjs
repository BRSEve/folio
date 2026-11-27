// End-to-end acceptance. The browser uses exactly the same UI as the user.
const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const url = process.env.DESK_URL || "http://127.0.0.1:8371";
const snapshotDir = process.env.DESK_REPORT_DIR;
const fixture = path.join(__dirname, "harbor-note.txt");
const question = "北堤观测站应在什么时间校准三号传感器，备用探头放在哪里？";
const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");

async function run() {
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
  });
  let page;
  try {
    const portrait = process.env.DESK_PORTRAIT === "1";
    page = await browser.newPage({
      viewport: portrait
        ? { width: 390, height: 844 }
        : { width: 1366, height: 900 },
      isMobile: portrait,
      hasTouch: portrait,
      locale: "zh-CN",
    });
    const report = {
      url,
      browser: browser.version(),
      device: portrait ? "桌面 Chromium 触控模拟" : "桌面 Chromium",
      steps: [],
    };
    function checkpoint(step) {
      report.steps.push(step);
      console.log(step);
      if (snapshotDir) {
        fs.mkdirSync(snapshotDir, { recursive: true });
        fs.writeFileSync(
          path.join(snapshotDir, "progress.json"),
          JSON.stringify(report, null, 2),
        );
      }
    }
    const press = (locator) => (portrait ? locator.tap() : locator.click());
    async function snapshot(name, fullPage = false) {
      if (snapshotDir) {
        fs.mkdirSync(snapshotDir, { recursive: true });
        await page.screenshot({
          path: path.join(snapshotDir, name + ".png"),
          fullPage,
        });
      }
    }
    await page.goto(url);
    await page.waitForFunction(
      () => document.getElementById("total").textContent !== "—",
      null,
      { timeout: 60000 },
    );
    // A distinct question term prevents previous acceptance files matching by accident.
    const runId = "ND-" + Date.now().toString(36).toUpperCase();
    const filename = "harbor-" + runId + ".txt";
    const cabinet = "C-" + (100 + (Date.now() % 900));
    const time = "16:" + String(Date.now() % 60).padStart(2, "0");
    const bytes = Buffer.from(
      fs
        .readFileSync(fixture, "utf8")
        .replace("ND-4827", runId)
        .replace("14:35", time)
        .replace("B-17", cabinet),
    );
    const uploaded = page.waitForResponse(
      (r) => r.request().method() === "PUT",
      { timeout: 90000 },
    );
    await page
      .locator("#picker")
      .setInputFiles({ name: filename, mimeType: "text/plain", buffer: bytes });
    const upload = await uploaded;
    assert.equal(upload.status(), 200);
    report.upload = {
      name: filename,
      bytes: bytes.length,
      status: upload.status(),
    };
    checkpoint("Graphon 上传完成");
    const row = page.locator("#rows tr").filter({ hasText: filename });
    await row.getByText("已索引", { exact: true }).waitFor({ timeout: 360000 });
    report.index = "ready";
    if (portrait) {
      const layout = await page.evaluate(() => {
        const table = document.querySelector(".table-scroll");
        const button = document.querySelector("#rows .small-action");
        const box = button.getBoundingClientRect();
        return {
          width: innerWidth,
          pageWidth: document.documentElement.scrollWidth,
          tableWidth: table.clientWidth,
          tableContentWidth: table.scrollWidth,
          actionWidth: box.width,
          actionHeight: box.height,
        };
      });
      assert.ok(
        layout.pageWidth <= layout.width &&
          layout.tableContentWidth <= layout.tableWidth,
      );
      assert.ok(layout.actionWidth >= 44 && layout.actionHeight >= 44);
      report.layout = layout;
    }
    await snapshot("files");
    checkpoint("索引完成，已记录布局");
    await press(row.getByRole("button", { name: "精读" }));
    for (const mode of ["file", "search"]) {
      if (mode === "search") await page.locator("#scope").selectOption("");
      const q = "记录 " + runId + " 中，" + question;
      await page.locator("#question").fill(q);
      if (portrait) {
        await page.locator("#question").focus();
        await page.setViewportSize({ width: 390, height: 480 });
        await page.locator("#send").scrollIntoViewIfNeeded();
        const target = await page.locator("#send").boundingBox();
        assert.ok(target && target.width >= 44 && target.height >= 44);
        await snapshot("input-" + mode);
      }
      const reply = page.waitForResponse((r) => r.url().endsWith("/api/ask"), {
        timeout: 150000,
      });
      await press(page.locator("#send"));
      const response = await reply;
      if (portrait) await page.setViewportSize({ width: 390, height: 844 });
      const data = await response.json();
      assert.equal(response.status(), 200, JSON.stringify(data.detail));
      assert.equal(data.mode, mode);
      assert.equal(data.model, "DeepSeek V4.1 Flash");
      assert.ok(data.answer.replaceAll("：", ":").includes(time));
      assert.ok(data.answer.includes(cabinet));
      const id = data.cited.find(
        (i) => data.evidence[i - 1]?.name === filename,
      );
      assert.ok(id, "回答没有引用本次上传的文件");
      const source = data.evidence[id - 1];
      assert.ok(source.text.includes(runId));
      await press(
        page
          .getByRole("button", { name: "查看来源 " + id, exact: true })
          .last(),
      );
      const card = page
        .locator(".reply")
        .last()
        .locator(".source")
        .filter({
          has: page.getByText("[" + id + "] " + filename, { exact: true }),
        });
      assert.equal(
        await card.evaluate((el) => el === document.activeElement),
        true,
      );
      const opening = page.waitForEvent("popup");
      await press(card.getByRole("link", { name: "打开原文" }));
      const original = await opening;
      await original.waitForLoadState();
      assert.ok((await original.locator("body").innerText()).includes(runId));
      if (snapshotDir && mode === "search") {
        await original.screenshot({
          path: path.join(snapshotDir, "original.png"),
        });
      }
      await original.close();
      const downloading = page.waitForEvent("download");
      await press(card.getByRole("link", { name: /下载此版本原件/ }));
      const download = await downloading;
      assert.equal(download.suggestedFilename(), filename);
      const digest = sha(fs.readFileSync(await download.path()));
      assert.equal(digest, sha(bytes));
      report[mode] = {
        question: q,
        answer: data.answer,
        model: data.model,
        cited: data.cited,
        source,
        sha256: digest,
      };
      checkpoint(mode + " 引用定位、打开原文、下载摘要一致");
    }
    await snapshot("answer");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await snapshot("mobile", true);
    report.mobileWidth = 390;
    report.finished = new Date().toISOString();
    if (snapshotDir)
      fs.writeFileSync(
        path.join(snapshotDir, "acceptance.json"),
        JSON.stringify(report, null, 2),
      );
    console.log(JSON.stringify(report, null, 2));
  } catch (err) {
    if (page && snapshotDir) {
      fs.mkdirSync(snapshotDir, { recursive: true });
      await page
        .screenshot({ path: path.join(snapshotDir, "failure.png") })
        .catch(() => {});
    }
    throw err;
  } finally {
    await browser.close();
  }
}
run().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
