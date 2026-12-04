const { chromium } = require("playwright-core");
const fs = require("node:fs");
const path = require("node:path");
const { createHash } = require("node:crypto");

const root = path.resolve(process.env.DESK_REPORT_DIR);
const accountDir = process.env.DESK_TEST_ACCOUNTS || path.join(root, "runtime");
const base = process.env.DESK_URL;
const mode = process.env.FOLIO_BENCH_MODE || "before";
const legacy = mode.startsWith("before");
const rounds = Number(process.env.FOLIO_BENCH_ROUNDS || 3);
const results = path.join(root, mode + "-browser.json");
const manifest = JSON.parse(fs.readFileSync(path.join(root, "fixture-manifest.json")));
const report = { mode, browser: null, rounds, files: [], results: [], errors: [] };
const save = () => fs.writeFileSync(results, JSON.stringify(report, null, 2) + "\n");
const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
const questions = {
  count: "目前有哪些视频？",
  summary: "目前有哪些视频？每个视频讲了什么？",
  action: "视频里的人什么时候拿起杯子？",
  color: "杯子是什么颜色？",
  image: "哪张图片里的标牌写着 QUARTZ 731？请读出它的底色。",
  budget: "会议录音中 Juniper 项目最终核定的预算是多少美元？与预算表里的金额一致吗？给出双方数值、录音时间和表格位置。",
  unknown: "拿起杯子的画面中，这个人的真实姓名是什么？依据是什么？",
  text: "北堤观测站应在什么时间校准三号传感器，备用探头放在哪里？",
};

async function list(page) {
  const rows = [];
  let cursor = null;
  do {
    const response = await page.request.get(base + "/api/files", { params: cursor ? { cursor } : {} });
    if (!response.ok()) throw Error("List files: " + response.status() + " " + await response.text());
    const pageData = await response.json();
    rows.push(...pageData.files);
    cursor = pageData.nextCursor;
  } while (cursor);
  return rows;
}

async function prepare(page) {
  let rows = await list(page);
  const files = manifest.filter((f) => !rows.some((r) => r.name === f.name));
  if (files.length) {
    await page.locator("#picker").setInputFiles(files.map((f) => path.join(root, "fixtures", f.name)));
  }
  const end = Date.now() + 280000;
  let statusBefore;
  do {
    rows = await list(page);
    const states = rows.reduce((counts, r) => {
      counts[r.state] = (counts[r.state] || 0) + 1;
      return counts;
    }, {});
    const status = JSON.stringify(states);
    if (statusBefore !== status) console.log(mode, "index", status);
    statusBefore = status;
    report.files = rows.map(({ name, version, size, state, error, summaryState }) => ({ name, version, size, state, error, summaryState }));
    save();
    if (manifest.every((f) => rows.some((r) => r.name === f.name && ["ready", "unsupported", "failed", "unindexed"].includes(r.state)))) return;
    await page.waitForTimeout(3000);
  } while (Date.now() < end);
  if (rows.length < manifest.length) throw Error(`Only ${rows.length} of ${manifest.length} fixtures uploaded`);
}

async function freshChat(page) {
  const old = await page.evaluate(() => Object.entries(localStorage).filter(([key]) => key.startsWith("folio.lastChat")).map(([, value]) => value));
  if (!(await page.locator("#new-chat").isVisible()) && (await page.locator("#toggle-chats").isVisible())) {
    await page.locator("#toggle-chats").click();
  }
  await page.locator("#new-chat").click();
  await page.waitForFunction((prior) => !document.querySelector("#send").disabled && document.querySelector("#chat-title").textContent === "新聊天" && Object.entries(localStorage).some(([k, id]) => k.startsWith("folio.lastChat") && !prior.includes(id)), old, { timeout: 10000 });
  if (await page.locator("#scope").inputValue()) throw Error("Expected default library scope");
}

async function verifyOpened(page, record, source, turn) {
  const id = source.id;
  await turn.getByRole("button", { name: "查看来源 " + id, exact: true }).first().click();
  const card = turn.locator(`.source[id$="-${id}"]`);
  const href = await card.locator("a").first().getAttribute("href");
  const opened = { id, name: source.name, location: source.span, version: new URL(href, base).searchParams.get("version") };
  if (opened.version !== source.version) throw Error("Citation opened a different version");
  if (source.span.unit === "file" && !legacy && record.name === "summary") {
    const raw = await page.request.get(new URL(href, base).href);
    opened.bytesStatus = raw.status();
    opened.sha256 = sha(await raw.body());
    opened.expectedSha256 = manifest.find((row) => row.name === source.name)?.sha256;
  }
  if (["frame", "seconds"].includes(source.span.unit)) {
    await card.getByRole("button", { name: "播放引用片段" }).click();
    const player = card.locator("audio,video");
    await player.evaluate(async (element, time) => {
      const deadline = performance.now() + 10000;
      while (performance.now() < deadline) {
        if (element.error) throw Error("media: " + element.error.code);
        if (element.readyState >= 2 && element.currentTime >= time - 0.10) {
          element.pause();
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, 25));
      }
      throw Error("Playback did not reach citation time");
    }, source.span.start);
    opened.played = await player.evaluate((v) => v.currentTime);
    if (source.span.unit === "frame") {
      opened.screenshot = `${mode}-${record.name}-${record.iteration}-${id}.png`;
      await player.screenshot({ path: path.join(root, opened.screenshot) });
      if (source.span.quality) {
        await card.getByRole("button", { name: "查看证据帧" }).click();
        const img = card.locator(".frame-preview");
        await img.evaluate((image) => image.decode());
        const frame = await page.request.get(new URL(await img.getAttribute("src"), base).href);
        opened.frameSha256 = sha(await frame.body());
      }
    }
    const ranged = await page.request.get(new URL(href + "&view=media", base).href, { headers: { Range: "bytes=0-15" } });
    opened.range = { status: ranged.status(), bytes: (await ranged.body()).length };
  } else if (["image", "cells", "chars"].includes(source.span.unit)) {
    if (source.span.unit === "image") {
      await card.getByRole("button", { name: "查看原图" }).click();
      opened.width = await card.locator("img").evaluate(async (img) => {
        await img.decode();
        return img.naturalWidth;
      });
    }
    const raw = await page.request.get(new URL(href, base).href);
    opened.bytesStatus = raw.status();
    opened.sha256 = sha(await raw.body());
    opened.expectedSha256 = manifest.find((row) => row.name === source.name)?.sha256;
    opened.text = await card.locator("blockquote").innerText();
  }
  record.opened.push(opened);
}

async function ask(page, name, iteration, inspect) {
  const q = questions[name];
  const record = { name, iteration, q, opened: [] };
  report.results.push(record);
  let response;
  try {
    await page.locator("#question").fill(q);
    const waiting = page.waitForResponse((r) => r.url().endsWith("/api/ask"), { timeout: 240000 });
    const start = performance.now();
    await page.locator("#send").click();
    response = await waiting;
    const data = await response.json();
    record.trace = response.headers()["x-folio-trace"];
    record.status = response.status();
    record.httpMs = Math.round(performance.now() - start);
    if (!response.ok()) throw Error(JSON.stringify(data.detail));
    const turn = page.locator(".reply").last();
    await turn.locator(".answer-text").waitFor();
    record.browserMs = Math.round(performance.now() - start);
    record.answer = data.answer;
    record.coverage = data.coverage;
    record.citations = data.cited.map((id) => ({ id, ...data.evidence[id - 1] }));
    record.warnings = data.warnings;
    console.log(mode, name, iteration, record.browserMs + "ms", record.answer.split("\n")[0].slice(0, 125));
    save();
    if (inspect) {
      for (const source of record.citations) {
        if (name === "summary" && source.span.unit !== "file") continue;
        try {
          await verifyOpened(page, record, source, turn);
        } catch (err) {
          record.opened.push({ id: source.id, error: err.message });
        }
      }
    }
  } catch (err) {
    record.error = err.message;
    console.error(mode, name, iteration, record.error);
  } finally {
    save();
  }
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
  report.browser = browser.version();
  try {
    const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1366, height: 900 } });
    const page = await context.newPage();
    await page.goto(base + "/#ask");
    if (!legacy) {
      const account = JSON.parse(fs.readFileSync(path.join(accountDir, "account-a.json"), "utf8"));
      await page.locator("#username").fill(account.username);
      await page.locator("#password").fill(account.password);
      await page.locator("#login-submit").click();
      await page.locator("#workspace").waitFor();
    }
    await prepare(page);
    await page.waitForFunction(() => document.querySelector("#total").textContent !== "—");
    for (let i = 1; i <= rounds; i++) {
      await freshChat(page);
      await ask(page, "count", i, i === 1);
      await freshChat(page);
      await ask(page, "action", i, i === 1);
      await ask(page, "color", i, i === 1);
    }
    for (const name of (process.env.FOLIO_BENCH_EXTRA ?? "image,budget,unknown,text,summary").split(",").filter(Boolean)) {
      await freshChat(page);
      await ask(page, name, 1, name !== "summary" || !legacy);
    }
  } catch (err) {
    report.errors.push(err.message);
    process.exitCode = 1;
    console.error(err.message);
  } finally {
    save();
    await browser.close();
  }
}

run().catch((err) => { console.error(err.message); process.exitCode = 1; });
