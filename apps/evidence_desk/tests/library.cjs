// Exercise only the default scope, using the configured live Folio instance.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs"),
  path = require("node:path"),
  crypto = require("node:crypto");
const url = process.env.DESK_URL || "http://127.0.0.1:8371",
  dir = process.env.DESK_REPORT_DIR;
const cases = {
  videos: "目前有哪些视频？每个视频讲了什么？",
  count: "当前文件库一共有多少个文件？逐个列出文件名。",
  image: "哪张图片里的标牌写着 QUARTZ 731？请读出它的底色。",
  video:
    "视频里的人什么时候开始把杯子从桌面拿起来？杯子是什么颜色？请给我看对应片段。",
  budget:
    "会议录音中 Juniper 项目最终核定的预算是多少美元？与预算表里的金额一致吗？给出双方数值、录音时间和表格位置。",
  unknown: "拿起杯子的画面中，这个人的真实姓名是什么？依据是什么？",
};
async function run() {
  fs.mkdirSync(dir, { recursive: true });
  const b = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
  });
  try {
    for (const id of process.argv.slice(2)) {
      const q = cases[id];
      const p = await b.newPage();
      const record = { q };
      try {
        await p.goto(url + "/#ask");
        await p.waitForFunction(
          () => document.querySelector("#total").textContent !== "—",
        );
        assert.equal(await p.locator("#scope").inputValue(), "");
        const files = [];
        let cursor = null;
        do {
          const r = await p.request.get(url + "/api/files", {
            params: cursor ? { cursor } : {},
          });
          assert.ok(r.ok());
          const data = await r.json();
          files.push(...data.files);
          cursor = data.nextCursor;
        } while (cursor);
        const r = p.waitForResponse((r) => r.url().endsWith("/api/ask"), {
          timeout: 900000,
        });
        await p.locator("#question").fill(q);
        await p.locator("#send").click();
        const response = await r;
        const data = await response.json();
        assert.equal(response.status(), 200, JSON.stringify(data.detail));
        Object.assign(record, {
          answer: data.answer,
          covered: data.coverage,
          citations: data.cited.map((i) => ({
            id: i,
            ...data.evidence[i - 1],
          })),
          warnings: data.warnings,
          opened: [],
        });
        await p.waitForFunction(
          () => !document.querySelector("#send").disabled,
        );
        const card = p.locator(".reply").last();
        if (id === "count" || id === "videos") {
          const expected = files.filter(
            (f) =>
              id === "count" ||
              f.type.startsWith("video/") ||
              /\.(mp4|mov|webm)$/i.test(f.name),
          );
          assert.deepEqual(
            data.coverage.map((f) => f.key).sort(),
            expected.map((f) => f.key).sort(),
          );
          assert.ok(data.answer.includes("共 " + expected.length + " 个文件"));
          if (id === "count") assert.ok(expected.length > 8);
          for (const f of expected) {
            assert.ok(data.answer.includes(f.name));
            assert.ok(record.citations.some((s) => s.key === f.key));
          }
          if (id === "videos")
            assert.ok(
              data.coverage.every(
                (f) => f.status === "已摘要" || f.status.startsWith("未完成"),
              ),
            );
        }
        for (const s of record.citations) {
          await card
            .getByRole("button", { name: "查看来源 " + s.id, exact: true })
            .first()
            .click();
          const src = card.locator('.source[id$="-' + s.id + '"]');
          assert.ok(await src.isVisible());
          const href = await src.locator("a").first().getAttribute("href");
          assert.equal(
            new URL(href, url).searchParams.get("version"),
            s.version,
          );
          const opened = { id: s.id, name: s.name, location: s.span };
          if (
            id === "image" &&
            s.name === "item-a.png" &&
            s.span.unit === "image"
          ) {
            await src.getByRole("button", { name: "查看原图" }).click();
            const img = src.locator("img");
            assert.equal(
              await img.evaluate(async (i) => {
                await i.decode();
                return i.naturalWidth;
              }),
              640,
            );
            const r = await p.request.get(
              new URL(await img.getAttribute("src"), url).href,
            );
            opened.sha256 = crypto
              .createHash("sha256")
              .update(await r.body())
              .digest("hex");
            await img.screenshot({ path: path.join(dir, "image.png") });
          }
          if (
            (id === "video" &&
              s.name === "item-b.mp4" &&
              s.span.unit === "frame") ||
            (id === "budget" &&
              s.name === "item-c.wav" &&
              s.span.unit === "seconds")
          ) {
            await src.getByRole("button", { name: "播放引用片段" }).click();
            const player = src.locator("audio,video");
            const t = s.span.start;
            await player.evaluate(async (v, t) => {
              await new Promise((resolve, reject) => {
                const stop = setTimeout(
                  () => reject(Error("media timeout")),
                  45000,
                );
                function check() {
                  if (v.readyState >= 2 && v.currentTime >= t - 0.1) {
                    clearTimeout(stop);
                    v.pause();
                    resolve();
                  } else setTimeout(check, 50);
                }
                check();
              });
            }, t);
            opened.played = await player.evaluate((v) => v.currentTime);
            assert.ok(Math.abs(opened.played - t) < 1.5);
            await player.screenshot({
              path: path.join(dir, id + "-" + s.id + ".png"),
            });
          }
          if (
            id === "budget" &&
            s.name === "item-d.xlsx" &&
            s.span.unit === "cells"
          ) {
            const download = p.waitForEvent("download");
            await src.locator("a").first().click();
            const d = await download;
            const bytes = fs.readFileSync(await d.path());
            opened.sha256 = crypto
              .createHash("sha256")
              .update(bytes)
              .digest("hex");
            assert.equal(
              opened.sha256,
              crypto
                .createHash("sha256")
                .update(fs.readFileSync(process.env.DESK_TEST_SHEET))
                .digest("hex"),
            );
            opened.row = await src.locator("blockquote").innerText();
          }
          record.opened.push(opened);
        }
        if (id === "image") {
          assert.match(data.answer, /QUARTZ\s*731/i);
          assert.match(data.answer, /绿|青/);
          assert.ok(record.opened.some((s) => s.sha256));
        }
        if (id === "video") {
          assert.match(data.answer, /红/);
          assert.match(data.answer, /4(?:\.0)?\s*[–—至]\s*4\.5\s*秒/);
          assert.ok(
            record.opened.some((s) => s.played >= 3.9 && s.played <= 4.3),
          );
          assert.ok(
            record.opened.some((s) => s.played >= 4.4 && s.played <= 4.9),
          );
        }
        if (id === "budget") {
          assert.match(data.answer.replaceAll(",", ""), /46800|4\.68\s*万/);
          assert.match(data.answer.replaceAll(",", ""), /46200|4\.62\s*万/);
          assert.match(data.answer, /美元|USD/);
          assert.ok(record.opened.some((s) => s.played >= 0));
          assert.ok(
            record.opened.some(
              (s) => s.row?.includes("B2") && s.row.includes("46200"),
            ),
          );
        }
        if (id === "unknown") {
          assert.match(data.answer, /不足|无法|不能|缺少|没有|未提供/);
          assert.doesNotMatch(data.answer, /· \d+(?:\.\d+)?–\d+(?:\.\d+)? 秒/);
        }
        record.passed = true;
      } catch (err) {
        record.error = err.message;
        process.exitCode = 1;
      } finally {
        fs.writeFileSync(
          path.join(dir, id + ".json"),
          JSON.stringify(record, null, 2),
        );
        console.log(id, record.passed || record.error, record.answer);
        await p.close();
      }
    }
  } finally {
    await b.close();
  }
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
