// Real model, storage, media playback and browser-local persistence.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createHash } = require("node:crypto");
const url = process.env.DESK_URL || "http://127.0.0.1:8371";
const media = process.argv[2];
const reportDir = process.env.DESK_REPORT_DIR;
const options = {
  executablePath: process.env.CHROMIUM_PATH || undefined,
  locale: "zh-CN",
  viewport: { width: 390, height: 844 },
  isMobile: true,
  hasTouch: true,
};
const sha = (b) => createHash("sha256").update(b).digest("hex");
const report = { url, device: "桌面 Chromium，390×844 触控模拟", turns: [] };
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "folio-chats-"));
let ctx, page;
async function open() {
  ctx = await chromium.launchPersistentContext(profile, options);
  page = await ctx.newPage();
  const r = await page.goto(url + "/#ask");
  assert.equal(r.status(), 200);
  assert.ok(!r.headers()["www-authenticate"]);
  await page.waitForFunction(
    () => document.querySelector("#total").textContent !== "—",
  );
  report.browser = ctx.browser().version();
}
async function clickList(name) {
  if (!(await page.locator("#chat-sidebar").isVisible()))
    await page.locator("#toggle-chats").click();
  await page.getByRole("button", { name, exact: true }).click();
  await page
    .getByRole("heading", {
      name: name === "新建聊天" ? "新聊天" : name,
      exact: true,
    })
    .waitFor();
}
async function rename(name) {
  page.once("dialog", (dialog) => dialog.accept(name));
  await page.locator("#rename-chat").click();
  await page.getByRole("heading", { name, exact: true }).waitFor();
}
async function pick(name) {
  await page.locator("#nav-files").click();
  let row = page.locator("#rows tr").filter({ hasText: name }).first();
  if (!(await row.count())) {
    await page.locator("#picker").setInputFiles(path.join(media, name));
  }
  await row.getByText("已索引", { exact: true }).waitFor({ timeout: 480000 });
  const original = await page.request.get(
    new URL(
      await row
        .getByRole("link", { name: "下载 " + name })
        .getAttribute("href"),
      url,
    ).href,
  );
  assert.equal(
    sha(await original.body()),
    sha(fs.readFileSync(path.join(media, name))),
  );
  await row.getByRole("button", { name: "问此文件" }).click();
  await page.locator("#question").waitFor();
}
async function ask(q, expectedHistory) {
  await page.locator("#question").fill(q);
  const waiting = page.waitForResponse((r) => r.url().endsWith("/api/ask"), {
    timeout: 180000,
  });
  await page.locator("#send").click();
  const r = await waiting,
    data = await r.json(),
    body = r.request().postDataJSON();
  assert.equal(r.status(), 200, JSON.stringify(data.detail));
  assert.deepEqual(
    body.history.map((h) => h.content),
    expectedHistory,
  );
  assert.equal(data.model, "DeepSeek V4.1 Flash");
  await page.waitForFunction(() => !document.getElementById("send").disabled);
  report.turns.push({
    q,
    answer: data.answer,
    historyLength: body.history.length,
    cited: data.cited.map((i) => data.evidence[i - 1]),
    warnings: data.warnings,
  });
  console.log(q, data.answer);
  return data;
}
async function citation(card, data, i, button) {
  const id = data.cited.find((n) => data.evidence[n - 1].span.unit === i);
  assert.ok(id, "missing " + i + " citation");
  await card
    .getByRole("button", { name: "查看来源 " + id, exact: true })
    .first()
    .click();
  const source = card.locator('.source[id$="-' + id + '"]');
  await source.getByRole("button", { name: button }).click();
  return source;
}
async function run() {
  fs.mkdirSync(reportDir, { recursive: true });
  await open();
  await rename("标牌核查");
  await pick("item-a.png");
  const q1 = "标牌上印了什么？请逐字读出。",
    a1 = await ask(q1, []);
  assert.match(a1.answer, /QUARTZ\s*731/i);
  let source = await citation(
    page.locator(".reply").last(),
    a1,
    "image",
    "查看原图",
  );
  const image = source.locator("img");
  assert.equal(
    await image.evaluate(async (i) => {
      await i.decode();
      return i.naturalWidth;
    }),
    640,
  );
  const bytes = await page.request.get(
    new URL(await image.getAttribute("src"), url).href,
  );
  report.imageSha256 = sha(await bytes.body());
  assert.equal(
    report.imageSha256,
    sha(fs.readFileSync(path.join(media, "item-a.png"))),
  );
  await image.screenshot({ path: path.join(reportDir, "image.png") });
  const follow = await ask("它的底色是什么？", [q1, a1.answer]);
  assert.match(follow.answer, /绿|青/);
  await clickList("新建聊天");
  await rename("杯子动作");
  await pick("item-b.mp4");
  const q2 = "画面中的人约在什么时候开始把杯子从桌面拿起来？杯子是什么颜色？",
    a2 = await ask(q2, []);
  assert.match(a2.answer, /红/);
  assert.match(a2.answer, /[34](\.\d+)?\s*秒?|四秒/);
  const frameId = a2.cited.find(
    (i) =>
      a2.evidence[i - 1].span.unit === "frame" &&
      a2.evidence[i - 1].span.start >= 3,
  );
  assert.ok(frameId);
  const videoCard = page.locator(".reply").last();
  await videoCard
    .getByRole("button", { name: "查看来源 " + frameId, exact: true })
    .first()
    .click();
  const videoSource = videoCard.locator('.source[id$="-' + frameId + '"]');
  await videoSource.getByRole("button", { name: "播放引用片段" }).click();
  const video = videoSource.locator("video");
  const stamp = a2.evidence[frameId - 1].span.start;
  await page.waitForFunction((t) => {
    const v = document.querySelector("video");
    return v && v.readyState >= 2 && v.currentTime >= t - 0.05;
  }, stamp);
  report.video = await video.evaluate((v) => {
    v.pause();
    return {
      time: v.currentTime,
      width: v.videoWidth,
      duration: v.duration,
      url: v.currentSrc,
    };
  });
  assert.ok(Math.abs(report.video.time - stamp) < 1.5);
  assert.equal(report.video.width, 640);
  const ranged = await page.request.get(report.video.url.split("#")[0], {
    headers: { Range: "bytes=0-15" },
  });
  assert.equal(ranged.status(), 206);
  assert.equal((await ranged.body()).length, 16);
  await video.screenshot({ path: path.join(reportDir, "video.png") });
  await page.reload();
  await page.getByText(q2, { exact: true }).waitFor();
  assert.equal(await page.locator("#chat-title").innerText(), "杯子动作");
  assert.equal(await page.locator(".reply").count(), 1);
  await ctx.close();
  await open();
  await page.getByText(q2, { exact: true }).waitFor();
  await clickList("标牌核查");
  assert.equal(await page.locator(".reply").count(), 2);
  await citation(page.locator(".reply").first(), a1, "image", "查看原图");
  assert.equal(
    new URL(
      await page.locator(".source img").getAttribute("src"),
      url,
    ).searchParams.get("version"),
    a1.evidence[a1.cited[0] - 1].version,
  );
  await clickList("杯子动作");
  page.once("dialog", (d) => d.dismiss());
  await page.locator("#delete-chat").click();
  assert.equal(await page.locator("#chat-title").innerText(), "杯子动作");
  page.once("dialog", (d) => d.accept());
  await page.locator("#delete-chat").click();
  await page.getByRole("heading", { name: "标牌核查", exact: true }).waitFor();
  assert.equal(await page.locator(".reply").count(), 2);
  assert.equal(await page.locator("#chat-list button").count(), 1);
  await page.reload();
  await page.getByText(q1, { exact: true }).waitFor();
  assert.equal(await page.locator("#chat-list button").count(), 1);
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  await page.screenshot({
    path: path.join(reportDir, "mobile.png"),
    fullPage: true,
  });
  const browser = await chromium.launch({
    executablePath: options.executablePath,
  });
  try {
    const other = await browser.newPage({
      viewport: { width: 1366, height: 900 },
    });
    await other.goto(url + "/#ask");
    await other.locator("#new-chat").waitFor();
    await other.waitForFunction(
      () =>
        document.getElementById("total").textContent !== "—" &&
        !document.getElementById("send").disabled,
    );
    assert.equal(await other.locator(".reply").count(), 0);
    assert.equal(await other.locator("#chat-title").innerText(), "新聊天");
    assert.equal(await other.locator("#chat-list button").count(), 1);
    assert.ok(
      await other
        .locator("#scope option")
        .allTextContents()
        .then((x) => x.includes("item-a.png") && x.includes("item-b.mp4")),
    );
  } finally {
    await browser.close();
  }
  report.checks = [
    "免登录",
    "图片原件摘要",
    "视频跳转与 206",
    "当前会话追问",
    "新会话历史为空",
    "刷新恢复",
    "重启浏览器恢复",
    "历史版本引用",
    "取消删除",
    "仅删除目标会话",
    "独立浏览器共享文件、聊天为空",
    "窄屏可折叠且无横向溢出",
  ];
  console.log(report.checks.join("，"));
}
run()
  .catch((e) => {
    console.error(e.stack);
    process.exitCode = 1;
  })
  .finally(async () => {
    fs.writeFileSync(
      path.join(reportDir, "results.json"),
      JSON.stringify(report, null, 2),
    );
    await ctx?.close();
    fs.rmSync(profile, { recursive: true, force: true });
  });
