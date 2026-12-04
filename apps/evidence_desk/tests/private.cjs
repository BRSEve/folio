// Real HTTPS browser checks with two pre-provisioned test accounts. Use synthetic files only.
const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");
const { createHash, randomUUID } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const origin = process.env.DESK_URL;
const reportDir = process.env.DESK_REPORT_DIR;
const accountDir = process.env.DESK_TEST_ACCOUNTS;
const phase = process.argv[2] || "prepare";
const id = () => randomUUID().replaceAll("-", "");
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const report = path.join(reportDir, "private-browser.json");
const sessionFile = path.join(accountDir, "restart-session.json");
const data = phase === "prepare" ? { results: {}, questions: [] } : JSON.parse(fs.readFileSync(report));

function record(name, result) {
  data.results[name] = result;
  fs.writeFileSync(report, JSON.stringify(data, null, 2) + "\n");
}

async function login(browser, name, mobile = false) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: mobile ? { width: 390, height: 844 } : { width: 1366, height: 900 }, isMobile: mobile, hasTouch: mobile });
  const page = await context.newPage();
  await page.goto(origin + "/#ask");
  const credentials = JSON.parse(fs.readFileSync(path.join(accountDir, `account-${name}.json`), "utf8"));
  await page.locator("#username").fill(credentials.username);
  await page.locator("#password").fill(credentials.password);
  await page.locator("#login-submit").click();
  await page.locator("#workspace").waitFor();
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  return page;
}

const get = (page, url, options) => page.request.get(origin + url, options);
const post = (page, url, body, options = {}) => page.request.post(origin + url, { ...options, headers: { Origin: origin, ...options.headers }, data: body });
const source = (item) => "/api/source?" + new URLSearchParams({ key: item.key, version: item.version });
const keyBody = ({ key, version }) => ({ key, version });

async function list(page, name) {
  const response = await get(page, "/api/files");
  assert.ok(response.ok());
  const rows = (await response.json()).files;
  return name ? rows.find((item) => item.name === name) : rows;
}

async function newChat(page) {
  const old = await page.evaluate(() => Object.entries(localStorage).filter(([key]) => key.startsWith("folio.lastChat.")).map(([, value]) => value));
  if (!(await page.locator("#new-chat").isVisible())) await page.locator("#toggle-chats").click();
  await page.locator("#new-chat").click();
  const handle = await page.waitForFunction((prior) => {
    if (document.querySelector("#send").disabled || document.querySelector("#chat-title").textContent !== "新聊天") return false;
    return Object.entries(localStorage).find(([key, id]) => key.startsWith("folio.lastChat.") && !prior.includes(id))?.[1];
  }, old);
  return handle.jsonValue();
}

async function ask(page, question) {
  const wait = page.waitForResponse((response) => response.url().endsWith("/api/ask"), { timeout: 180000 });
  await page.locator("#question").fill(question);
  await page.locator("#send").click();
  const response = await wait;
  const answer = await response.json();
  assert.equal(response.status(), 200, JSON.stringify(answer));
  await page.locator(".reply").last().locator(".answer-text").waitFor();
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  data.questions.push({ question, answer: answer.answer, citations: answer.cited.map((n) => ({ id: n, ...answer.evidence[n - 1] })), warnings: answer.warnings });
  return answer;
}

async function upload(page, name, bytes, { request = id(), original } = {}) {
  const params = new URLSearchParams({ name, size: bytes.length });
  if (original) {
    params.set("key", original.key);
    params.set("version", original.version);
  }
  const response = await page.request.put(`${origin}/api/uploads/${request}?${params}`, {
    headers: { Origin: origin, "Content-Type": "text/plain" }, data: bytes,
  });
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}

async function prepare(browser) {
  const a = await login(browser, "a");
  const b = await login(browser, "b");
  const video = await list(a, "item-b.mp4");
  const text = await list(a, "item-e.txt");
  assert.ok(video && text);
  const other = (await list(b, "item-f.txt")) || await upload(b, "item-f.txt", Buffer.from("白桦站的本次工作是记录潮位。"));
  assert.ok(other.stored);
  assert.equal((await list(b)).length, 1);
  assert.equal(await list(a, other.name), undefined);
  const chat = await newChat(a);
  const denied = {};
  denied.download = (await get(b, source(video))).status();
  denied.playback = (await get(b, source(video) + "&view=media", { headers: { Range: "bytes=0-15" } })).status();
  denied.remove = (await post(b, "/api/files/remove", keyBody(video))).status();
  denied.retry = (await post(b, "/api/files/retry", keyBody(video))).status();
  denied.history = (await get(b, "/api/chats/" + chat)).status();
  denied.rename = (await post(b, "/api/chats/" + chat, { title: "跨账户" })).status();
  denied.deleteChat = (await b.request.delete(origin + "/api/chats/" + chat, { headers: { Origin: origin } })).status();
  denied.attach = (await post(b, "/api/chats/" + (await newChat(b)), { file: keyBody(video) })).status();
  denied.frame = (await get(b, "/api/frame?" + new URLSearchParams({ ...keyBody(video), at: 4.5 }))).status();
  denied.question = (await post(b, "/api/ask", { chat, id: id(), question: "目前有哪些视频？" })).status();
  for (const status of Object.values(denied)) assert.equal(status, 404);
  record("crossAccountDenials", denied);
  const bCount = await ask(b, "目前有哪些视频？");
  assert.match(bCount.answer, /共 0 个文件/);
  const bSearch = await ask(b, "北堤观测站应在什么时间校准三号传感器？");
  assert.doesNotMatch(bSearch.answer, /16[:：]27|C-607/);
  assert.ok(bSearch.evidence.every((s) => s.key === other.key));
  record("privateSearch", { count: bCount.answer, answer: bSearch.answer });
  const playlist = await get(a, source(video) + "&view=media", { headers: { Range: "bytes=0-15" } });
  assert.equal(playlist.status(), 206);
  assert.equal((await playlist.body()).length, 16);
  record("ownerRange", { status: playlist.status(), range: playlist.headers()["content-range"] });
  const scopeDone = a.waitForResponse((r) => r.url().endsWith("/api/chats/" + chat) && r.request().method() === "POST");
  await a.locator("#scope").selectOption(text.key);
  assert.equal((await scopeDone).status(), 200);
  await a.waitForFunction(() => !document.querySelector("#send").disabled);
  const read = await ask(a, "三号传感器何时校准，备用探头放在哪里？");
  assert.match(read.answer, /16[:：]27/);
  assert.match(read.answer, /C-607/);
  const cite = read.cited.find((n) => read.evidence[n - 1].version === text.version);
  assert.ok(cite);
  const reply = a.locator(".reply").last();
  await reply.getByRole("button", { name: "查看来源 " + cite, exact: true }).first().click();
  const link = await reply.locator(`.source[id$="-${cite}"] a`).first().getAttribute("href");
  const original = await get(a, link);
  assert.equal(hash(await original.body()), text.sha256);
  const request = id();
  const replacement = Buffer.from("第二版验收文本。观测时间是 07:41。\n");
  const upgraded = await upload(a, text.name, replacement, { request, original: text });
  const retry = await upload(a, text.name, replacement, { request, original: text });
  assert.equal(upgraded.version, retry.version);
  assert.notEqual(upgraded.version, text.version);
  const old = await get(a, link);
  assert.equal(hash(await old.body()), text.sha256);
  record("oldVersion", { chat, key: text.key, citedVersion: text.version, latestVersion: upgraded.version, url: link, sha256: text.sha256, retryVersion: retry.version });
  const aMobile = await login(browser, "a", true);
  await aMobile.locator("#toggle-chats").click();
  const aTitle = await a.locator("#chat-title").innerText();
  await aMobile.getByRole("button", { name: aTitle, exact: true }).click();
  await aMobile.locator(".reply").last().locator(".answer-text").waitFor();
  assert.equal((await (await get(aMobile, "/api/chats/" + chat)).json()).turns[0].data.answer, read.answer);
  record("secondBrowserProfile", { viewport: "390×844 Chromium 触控模拟", sameChat: chat, sameAnswer: true });
  await a.context().storageState({ path: sessionFile });
  const bOwnedChat = await newChat(b);
  b.once("dialog", (dialog) => dialog.accept("验收重命名"));
  await b.locator("#rename-chat").click();
  await b.locator("#chat-title").filter({ hasText: /^验收重命名$/ }).waitFor();
  b.once("dialog", (dialog) => dialog.accept());
  await b.locator("#delete-chat").click();
  await b.locator("#chat-title").filter({ hasNotText: /^验收重命名$/ }).waitFor();
  assert.equal((await get(b, "/api/chats/" + bOwnedChat)).status(), 404);
  const removed = await post(b, "/api/files/remove", keyBody(other));
  assert.equal(removed.status(), 200);
  assert.equal((await list(b)).length, 0);
  const signOut = b.waitForResponse((r) => r.url().endsWith("/api/logout"));
  await b.locator("#logout").click();
  assert.equal((await signOut).status(), 200);
  assert.equal((await get(b, source(video))).status(), 401);
  record("ownChangesAndLogout", { renamed: true, deletedChat: true, removedFile: true, signedOutDownload: 401 });
}

async function restart(browser) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, storageState: sessionFile });
  const page = await context.newPage();
  await page.goto(origin + "/#ask");
  await page.locator("#workspace").waitFor();
  const saved = data.results.oldVersion;
  const chat = await get(page, "/api/chats/" + saved.chat);
  const download = await get(page, saved.url);
  assert.equal(chat.status(), 200);
  assert.equal(download.status(), 200);
  assert.equal(hash(await download.body()), saved.sha256);
  assert.equal((await list(page, "item-e.txt")).version, saved.latestVersion);
  assert.ok((await chat.json()).turns.some((t) => t.data?.evidence.some((s) => s.version === saved.citedVersion)));
  record("restart", { session: true, chat: 200, original: 200, sameHash: true, latest: saved.latestVersion });
}

async function legacy(browser) {
  const [sample] = JSON.parse(fs.readFileSync(path.join(reportDir, "legacy-test-manifest.json")));
  const title = "旧会话导入验收 " + id().slice(0, 8);
  const question = "保存了哪个测试文件？";
  const name = sample.key.split("/").at(-1);
  const old = [{
    id: id(), title, turns: [{ question, data: { answer: `本次保存了 ${name} [1]。`, evidence: [
      { name, key: sample.key, version: sample.version, span: { unit: "file" }, text: "文件清单" },
    ] } }],
  }];
  const outcomes = {};
  let exportBytes = Buffer.from(JSON.stringify(old));
  if (process.env.DESK_LEGACY_URL) {
    const page = await browser.newPage({ ignoreHTTPSErrors: true });
    const exported = await page.goto(process.env.DESK_LEGACY_URL + "/legacy-export.html");
    assert.equal(exported.status(), 200);
    await page.evaluate((records) => new Promise((resolve, reject) => {
      const request = indexedDB.open("folio.conversations", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("chats", { keyPath: "id" });
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const transaction = request.result.transaction("chats", "readwrite");
        for (const row of records) transaction.objectStore("chats").put(row);
        transaction.oncomplete = () => { request.result.close(); resolve(); };
        transaction.onerror = () => reject(transaction.error);
      };
    }), old);
    const download = page.waitForEvent("download");
    await page.locator("#export").click();
    exportBytes = fs.readFileSync(await (await download).path());
    assert.deepEqual(JSON.parse(exportBytes), old);
    outcomes.export = { downloaded: true, count: old.length };
    await page.context().close();
  }
  let own;
  for (const account of ["b", "a"]) {
    const page = await login(browser, account);
    const pending = page.waitForResponse((r) => r.url().endsWith("/api/chats/import"));
    await page.locator("#import-chat-file").setInputFiles({
      name: "folio-old-chats.json", mimeType: "application/json", buffer: exportBytes,
    });
    const res = await pending;
    assert.equal(res.status(), 200, await res.text());
    const result = await res.json();
    assert.equal(result.imported, 1);
    assert.equal(result.held, account === "b" ? 0 : 1);
    await page.getByRole("button", { name: title, exact: true }).click();
    await page.locator(".reply").getByRole("heading", { name: question }).waitFor();
    if (account === "b") {
      const reply = page.locator(".reply");
      await reply.getByRole("button", { name: "查看来源 1", exact: true }).click();
      const href = await reply.locator(".source a").first().getAttribute("href");
      const downloaded = await get(page, href);
      assert.equal(downloaded.status(), 200);
      assert.equal(hash(await downloaded.body()), sample.sha256);
      own = href;
      const versions = await list(page, name);
      outcomes.owned = { status: 200, hash: sample.sha256, version: versions.version, indexState: versions.state };
      data.questions.push({ question, answer: await reply.locator(".answer-text").innerText(), citations: [{ href }], opened: outcomes.owned });
    } else {
      assert.equal(await page.locator(".reply .answer-text").count(), 0);
      outcomes.other = { held: 1, originalStatus: (await get(page, own)).status() };
      assert.equal(outcomes.other.originalStatus, 404);
    }
  }
  record("legacyImport", outcomes);
}

(async () => {
  const browser = await chromium.launch();
  try {
    if (phase === "restart") await restart(browser);
    else if (phase === "legacy") await legacy(browser);
    else await prepare(browser);
    console.log(phase, JSON.stringify(data.results));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  record("error", error.message);
  console.error(error.message);
  process.exitCode = 1;
});
