"use strict";
const $ = (id) => document.getElementById(id);
const icons = {
  library: "M3 4h4v16H3z M10 4h4v16h-4z M16 5l3-1 4 15-3 1z",
  chat: "M20 14a3 3 0 0 1-3 3H9l-5 4v-4a2 2 0 0 1-2-2V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3z M7 8h9 M7 12h6",
  layers: "M12 3l9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5",
  lock: "M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3",
  refresh:
    "M20 7v5h-5 M4 17v-5h5 M5 8a8 8 0 0 1 14-1l1 5 M4 12l1 5a8 8 0 0 0 14-1",
  check: "M21 11v1a9 9 0 1 1-5-8 M8 11l3 3 10-10",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 6v6l4 2",
  upload: "M4 16v4h16v-4 M12 16V3 M7 8l5-5 5 5",
  plus: "M12 5v14 M5 12h14",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0z M15 15l6 6",
  arrow: "M4 12h15 M14 6l6 6-6 6",
  book: "M12 6c-3-2-6-2-10-1v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1z M12 6v14",
  doc: "M5 2h9l5 5v15H5z M14 2v6h5 M8 13h8 M8 17h6",
  trash: "M3 6h18 M8 6V3h8v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
  down: "M12 3v12 M7 10l5 5 5-5 M4 17v4h16v-4",
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", icons[name]);
  svg.append(path);
  return svg;
}
document
  .querySelectorAll("[data-icon]")
  .forEach((el) => el.append(icon(el.dataset.icon)));
function element(tag, value, className) {
  const el = document.createElement(tag);
  if (value != null) el.textContent = value;
  if (className) el.className = className;
  return el;
}
function route() {
  const ask = location.hash === "#ask";
  $("files-view").hidden = ask;
  $("ask-view").hidden = !ask;
  $("crumb").textContent = ask ? "证据问答" : "文件库";
  $("nav-files").setAttribute("aria-current", ask ? "false" : "page");
  $("nav-ask").setAttribute("aria-current", ask ? "page" : "false");
}
window.addEventListener("hashchange", route);
route();
function notice(message) {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}
async function api(path, body, method) {
  const options =
    body === undefined
      ? { method: method || "GET" }
      : {
          method: method || "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        };
  const response = await fetch("/api/" + path, options);
  if (response.status === 401 && path !== "login" && path !== "account") {
    location.reload();
    throw new Error("请重新登录。");
  }
  const data = await response.json();
  if (!response.ok) {
    const err = data.detail;
    if (typeof err === "string") throw new Error(err);
    if (Array.isArray(err)) throw new Error("输入格式无效，请检查后重试。");
    const reset = err?.resetsAt
      ? " 可于 " + new Date(err.resetsAt).toLocaleString("zh-CN") + " 后重试。"
      : "";
    throw new Error(
      (err?.provider ? err.provider + " · " : "") +
        (err?.message || "请求失败") +
        reset,
    );
  }
  return data;
}
const states = {
  ready: "可检索",
  preparing: "准备中",
  sending: "传输中",
  queued: "排队中",
  indexing: "索引中",
  unsupported: "格式不支持",
  failed: "索引失败",
  unindexed: "未启用",
};
const inProgress = new Set(["preparing", "sending", "queued", "indexing"]);
let files = [],
  visible = 25,
  loading = false,
  refreshAgain = false,
  poll;
let hasAtmBench = false;
let atmBenchModel = false;
function sourceUrl(item) {
  const shared = item.collection === "ATM-Bench";
  const params = new URLSearchParams({ key: item.key, version: item.version });
  if (shared && item.collectionTarget) params.set("target", item.collectionTarget);
  return (shared ? "/api/atm-bench/source?" : "/api/source?") + params;
}

let benchCursor = null;
let benchRequested = false;
let benchPage = 0;

async function loadAtmBench(reset) {
  if (!hasAtmBench) return;
  const page = ++benchPage;
  const rows = $("atm-bench-rows");
  const status = $("atm-bench-status");
  const more = $("atm-bench-more");
  const retry = $("atm-bench-retry");
  if (reset) {
    benchCursor = null;
    rows.replaceChildren();
  }
  benchRequested = true;
  more.hidden = retry.hidden = true;
  status.textContent = "正在读取 ATM-Bench 文件…";
  const params = new URLSearchParams({ kind: $("atm-bench-kind").value });
  if (benchCursor) params.set("cursor", benchCursor);
  try {
    const response = await api("atm-bench/files?" + params);
    if (page !== benchPage) return;
    for (const f of response.files) {
      const tr = element("tr");
      const name = element("span", f.name);
      name.title = f.key;
      const link = element("a", "下载", "small-action");
      link.href = sourceUrl(f);
      link.setAttribute("aria-label", "下载 " + f.name);
      for (const child of [name, element("span", states[f.state] || f.state, "state " + f.state), sizeLabel(f.size), link]) {
        const td = element("td");
        td.append(child);
        tr.append(td);
      }
      rows.append(tr);
    }
    benchCursor = response.nextCursor;
    more.hidden = !benchCursor;
    status.textContent = rows.children.length ? `已加载 ${rows.children.length} 个文件` : "这个分类暂无文件。";
  } catch (err) {
    if (page === benchPage) {
      status.textContent = err.message;
      retry.hidden = false;
    }
  }
}

$("atm-bench-library").ontoggle = () => {
  if ($("atm-bench-library").open && !benchRequested) loadAtmBench(true);
};
$("atm-bench-kind").onchange = () => loadAtmBench(true);
$("atm-bench-more").onclick = () => loadAtmBench(false);
$("atm-bench-retry").onclick = () => loadAtmBench(false);
let recognizing = false;
async function showPeople(f) {
  if (recognizing) return;
  recognizing = true;
  const panel = $("people");
  panel.hidden = false;
  panel.replaceChildren(
    element("h2", f.name),
    element("p", "正在本机分析视频…"),
  );
  panel.scrollIntoView({ block: "start" });
  try {
    const data = await api("people", { key: f.key, version: f.version });
    const link = element("a", "下载此次分析的原件");
    link.href = sourceUrl(data);
    panel.replaceChildren(element("h2", f.name), link);
    if (!data.events.length) panel.append(element("p", "采样帧未检出人脸。"));
    for (const e of data.events) {
      const card = element("details");
      card.append(
        element(
          "summary",
          e.start.toFixed(2) + "–" + e.end.toFixed(2) + " 秒 · " + e.label,
        ),
      );
      const img = element("img");
      img.alt = e.at.toFixed(2) + " 秒的检测框";
      img.src = "data:image/jpeg;base64," + e.jpeg;
      card.append(element("p", img.alt + "，首帧余弦分数 " + e.score), img);
      panel.append(card);
    }
  } catch (err) {
    panel.replaceChildren(element("p", err.message));
  } finally {
    recognizing = false;
  }
}
function sizeLabel(n) {
  if (n < 1024) return n + " B";
  return n < 1048576
    ? (n / 1024).toFixed(1) + " KiB"
    : (n / 1048576).toFixed(1) + " MiB";
}
function readable(f) {
  return (
    f.type.startsWith("text/") || /\.(txt|md|eml|log|csv|json)$/i.test(f.name)
  );
}
function drawFiles() {
  $("total").textContent = files.length;
  $("ready").textContent = files.filter((f) => f.state === "ready").length;
  $("pending").textContent = files.filter((f) =>
    inProgress.has(f.state),
  ).length;
  const matches = files.filter((f) =>
    f.name.toLowerCase().includes($("filter").value.trim().toLowerCase()),
  );
  $("rows").replaceChildren();
  for (const f of matches.slice(0, visible)) {
    const row = element("tr");
    const title = element("div", null, "file-name");
    const symbol = element("span", null, "doc-icon");
    symbol.append(icon("doc"));
    title.append(symbol, element("span", f.name));
    const status = element("div", null, "file-state");
    if (f.stored) status.append(element("small", "原件已保存"));
    status.append(
      element("span", states[f.state] || f.state, "state " + f.state),
    );
    if (f.error) status.append(element("small", f.error, "row-error"));
    if (f.state === "failed" || f.summaryState === "failed") {
      const retry = element("button", "重试", "small-action");
      retry.onclick = async () => {
        retry.disabled = true;
        try {
          await api("files/retry", { key: f.key, version: f.version });
          await refresh();
        } catch (err) {
          notice(err.message);
        } finally {
          retry.disabled = false;
        }
      };
      status.append(retry);
    }
    const actions = element("div", null, "actions");
    if (/\.mp4$/i.test(f.name)) {
      const people = element("button", "出镜人物", "small-action");
      people.onclick = () => showPeople(f);
      actions.append(people);
    }
    const ask = element(
      "button",
      readable(f) ? "精读" : "问此文件",
      "small-action",
    );
    ask.onclick = async () => {
      await chatReady;
      await selectFile(f);
      location.hash = "ask";
      $("question").focus();
    };
    actions.append(ask);
    const download = element("a", null, "small-action");
    download.append(icon("down"));
    download.href = sourceUrl(f);
    download.title = "下载 " + f.name;
    download.setAttribute("aria-label", download.title);
    const remove = element("button", null, "small-action");
    remove.append(icon("trash"));
    remove.title = "移除 " + f.name;
    remove.setAttribute("aria-label", remove.title);
    remove.onclick = async () => {
      if (!window.confirm("确定移除“" + f.name + "”？已有引用仍可回看保留的版本。"))
        return;
      remove.disabled = true;
      try {
        await api("files/remove", { key: f.key, version: f.version });
        await refresh();
      } catch (err) {
        $("notice").dataset.kind = "action";
        notice(err.message);
      } finally {
        remove.disabled = false;
      }
    };
    const replacement = element("button", "新版本", "small-action");
    replacement.setAttribute("aria-label", "上传 " + f.name + " 的新版本");
    replacement.onclick = () => {
      const picker = $("replacement");
      picker.onchange = () => {
        const batch = [...picker.files];
        picker.value = "";
        uploadFiles(batch, f);
      };
      picker.click();
    };
    actions.append(download, replacement, remove);
    const date = element("time", new Date(f.capturedAt || f.created).toLocaleDateString("zh-CN"));
    date.dateTime = f.capturedAt || f.created;
    date.title = (f.capturedAt ? "拍摄时间 " : "上传时间 ") + date.dateTime;
    for (const child of [
      title,
      status,
      sizeLabel(f.size),
      date,
      actions,
    ]) {
      const td = element("td");
      td.append(child);
      row.append(td);
    }
    $("rows").append(row);
  }
  $("empty").hidden = matches.length > 0;
  $("empty").textContent = files.length
    ? "没有匹配的文件。"
    : "文件库为空，上传第一份文件后即可查看索引进度。";
  $("more").hidden = visible >= matches.length;
}
function drawScope() {
  const selected = currentChat?.file;
  const scope = $("scope");
  scope.replaceChildren(new Option("全库问答", ""));
  if (hasAtmBench) {
    scope.options[0].textContent = "全库问答（个人文件及 ATM-Bench）";
    scope.add(new Option("仅个人文件库", "personal"));
    scope.add(new Option("仅 ATM-Bench", "atm-bench"));
  }
  for (const f of files) scope.add(new Option(f.name, f.key));
  if (selected) {
    const current = files.find((f) => f.key === selected.key);
    if (!current || current.version !== selected.version) {
      const stale = selected.key + ":old";
      scope.add(new Option(selected.name + "（原版本，请重选）", stale));
      scope.value = stale;
    } else scope.value = selected.key;
  } else if (currentChat?.scope === "atm-bench") {
    if (!hasAtmBench) scope.add(new Option("ATM-Bench（当前不可访问）", "atm-bench"));
    scope.value = "atm-bench";
  } else if (hasAtmBench && currentChat?.scope === "personal") scope.value = "personal";
  $("answer-engine").textContent = scope.value === "atm-bench" && !atmBenchModel ? "Graphon 检索" : "DeepSeek V4.1 Flash";
}
async function refresh() {
  if (loading) {
    refreshAgain = true;
    return;
  }
  loading = true;
  clearTimeout(poll);
  $("refresh").disabled = true;
  let retryLater = false;
  try {
    const seen = new Set();
    const next = new Map();
    let cursor = "";
    do {
      const data = await api(
        "files" + (cursor ? "?" + new URLSearchParams({ cursor }) : ""),
      );
      for (const f of data.files) next.set(f.key, f);
      cursor = data.nextCursor;
      if (cursor && seen.has(cursor))
        throw new Error("文件列表游标重复，请刷新。");
      seen.add(cursor);
    } while (cursor);
    files = Array.from(next.values());
    drawFiles();
    drawScope();
    if ($("notice").dataset.kind === "files") notice("");
  } catch (e) {
    $("notice").dataset.kind = "files";
    notice(e.message);
    if (!files.length) $("empty").textContent = "文件列表暂时不可用，请刷新。";
    retryLater = true;
  } finally {
    loading = false;
    $("refresh").disabled = false;
    if (refreshAgain) {
      refreshAgain = false;
      poll = setTimeout(refresh, 0);
    } else if (retryLater || files.some((f) => inProgress.has(f.state)))
      poll = setTimeout(refresh, retryLater ? 15000 : 4000);
  }
}
$("refresh").onclick = refresh;
$("more").onclick = () => {
  visible += 25;
  drawFiles();
};
$("filter").oninput = () => {
  visible = 25;
  drawFiles();
};
$("choose").onclick = () => $("picker").click();
async function uploadFiles(batch, replacement) {
  for (const file of batch) {
    const status = element("div", file.name + " · 正在准备上传…");
    $("uploads").append(status);
    if (!file.size || file.size > 104857600) {
      status.textContent = file.name + " · 请选择 1 字节至 100 MiB 的文件。";
      continue;
    }
    const params = new URLSearchParams({ name: file.name, size: file.size });
    if (replacement) {
      params.set("key", replacement.key);
      params.set("version", replacement.version);
    }
    const uploadUrl = "/api/uploads/" + chats.id() + "?" + params;
    async function send() {
      let retryable = true;
      status.textContent = file.name + " · 正在保存原件…";
      try {
        const sent = await fetch(uploadUrl, {
          method: "PUT",
          headers: { "Content-Type": file.type || "application/octet-stream" },
          body: file,
        });
        retryable = sent.status >= 500 || sent.status === 429;
        const saved = await sent.json();
        if (!sent.ok) throw new Error(typeof saved.detail === "string" ? saved.detail : "上传失败（HTTP " + sent.status + "）。");
        status.textContent = file.name + " · 原件已保存，等待索引";
        await refresh();
        setTimeout(() => status.remove(), 5000);
      } catch (err) {
        status.textContent = file.name + " · " + err.message;
        if (retryable) {
          const retry = element("button", "重试上传", "small-action");
          retry.onclick = send;
          status.append(retry);
        }
      }
    }
    await send();
  }
}
$("picker").onchange = (e) => {
  const batch = [...e.target.files];
  e.target.value = "";
  uploadFiles(batch);
};
for (const event of ["dragover", "dragenter"])
  $("drop").addEventListener(event, (e) => {
    e.preventDefault();
    $("drop").classList.add("drag");
  });
$("drop").ondragleave = () => $("drop").classList.remove("drag");
$("drop").ondrop = (e) => {
  e.preventDefault();
  $("drop").classList.remove("drag");
  uploadFiles([...e.dataTransfer.files]);
};
function locationLabel(span) {
  const pages = span.pages || (span.unit === "pages" ? span : null);
  if (pages)
    return (
      "第 " +
      pages.start +
      (pages.end > pages.start + 1 ? "–" + (pages.end - 1) : "") +
      " 页"
    );
  if (span.unit === "frame") return "画面 · " + span.start + " 秒";
  if (span.unit === "cells") return span.sheet + " · " + span.cells;
  if (span.unit === "image") return "原图";
  if (span.unit === "seconds") return span.start + "–" + span.end + " 秒";
  if (span.unit === "chars")
    return "字符 " + span.start + "–" + span.end + "（末位不含）";
  return "整份文件";
}
function sourceCard(s, id, turnId) {
  const shared = s.collection === "ATM-Bench";
  const entry = element("div", null, "source");
  entry.id = "source-" + turnId + "-" + id;
  entry.tabIndex = -1;
  const link = element("a", "下载此版本原件 ↗");
  link.href = sourceUrl(s);
  entry.append(
    element("strong", "[" + id + "] " + s.name),
    element("small", shared ? "ATM-Bench · " + locationLabel(s.span) : locationLabel(s.span)),
    element("blockquote", s.text),
  );
  if (s.memoryId) entry.append(element("small", "记忆 ID · " + s.memoryId));
  if (s.firstRank) {
    entry.append(element("small", "首次命中第 " + s.firstRank + " 位 · 原件版本 " + s.version));
    if (s.companion) {
      const companion = element("a", "查看完整附文 · " + s.companion.version);
      companion.href = sourceUrl({ ...s, ...s.companion }) + "&view=text";
      companion.target = "_blank";
      companion.rel = "noopener";
      entry.append(companion);
    }
  }
  if (s.capturedAt) entry.append(element("small", "拍摄时间 · " + s.capturedAt));
  if (s.available === false) {
    entry.append(element("p", "版本已删除。", "media-error"));
    return entry;
  }
  entry.append(link);
  if (/\.txt$/i.test(s.name) || (shared && s.key.startsWith("email/"))) {
    const open = element("a", "打开原文");
    open.href = sourceUrl(s) + "&view=text";
    open.target = "_blank";
    open.rel = "noopener";
    entry.append("　", open);
  }
  const video = /\.(mp4|webm|mov)$/i.test(s.name);
  const audio = /\.(wav|mp3|m4a|ogg|flac|aac)$/i.test(s.name);
  if (audio || video || /\.(jpg|jpeg|png|webp)$/i.test(s.name)) {
    const time = ["frame", "seconds"].includes(s.span.unit) ? s.span.start : 0;
    const open = element(
      "button",
      video || audio ? "播放引用片段" : "查看原图",
      "small-action",
    );
    open.onclick = () => {
      const player =
        entry.querySelector("img.preview,video,audio") ||
        element(audio ? "audio" : video ? "video" : "img");
      player.className = "preview";
      if (video || audio) {
        player.controls = true;
        player.playsInline = true;
        const playAt = () => {
          player.currentTime = time;
          player.play().catch(() => {});
        };
        if (player.readyState >= 1) playAt();
        else player.addEventListener("loadedmetadata", playAt, { once: true });
        if (!player.hasAttribute("src"))
          player.src = sourceUrl(s) + "&view=media#t=" + time;
      } else {
        player.alt = s.name;
        player.src = sourceUrl(s) + "&view=media";
      }
      player.onerror = async () => {
        if (entry.querySelector(".media-error")) return;
        let message = "浏览器无法预览此版本，请尝试下载原件。";
        if (!shared) {
          try {
            await api("file?" + new URLSearchParams({ key: s.key, version: s.version }));
          } catch (err) {
            message = err.message;
          }
        }
        entry.append(element("p", message, "media-error"));
      };
      entry.append(player);
    };
    entry.append("　", open);
  }
  if (!shared && s.span.unit === "frame" && s.span.quality) {
    const frame = element("button", "查看证据帧", "small-action");
    frame.onclick = () => {
      const img = entry.querySelector(".frame-preview") || element("img", null, "frame-preview");
      img.alt = locationLabel(s.span);
      img.src = "/api/frame?" + new URLSearchParams({ key: s.key, version: s.version, at: s.span.start, quality: s.span.quality });
      entry.append(img);
    };
    entry.append("　", frame);
  }
  return entry;
}

function visibleAnswer(data) {
  const visible = (i) => {
    const source = data.evidence[i - 1];
    return source && !["candidate", "read"].includes(source.status) &&
      !source.text?.startsWith("Graphon 命中的位置");
  };
  const text = data.answer.split("\n").flatMap((line) => {
    if (/^(?:ATM-Bench 命中证据|仅检索命中，尚未核验|(?:ATM-Bench 视频检索|按上一轮引用复核)候选)/.test(line.trim())) return [];
    const cites = [...line.matchAll(/\[(\d+)\]/g)];
    if (cites.length && cites.every((m) => !visible(Number(m[1])))) return [];
    return [line.replace(/\[(\d+)\]/g, (ref, i) => visible(Number(i)) ? ref : "")];
  }).join("\n").trim();
  return {text: text || "这次没有可回看的回答。", cited: data.cited.filter(visible)};
}

function drawTurn(turn) {
  const card = element("article", null, "reply");
  card.append(element("h3", turn.question));
  if (!turn.data) {
    card.append(
      element(
        "p",
        turn.state === "running" || pending.has(turn.id)
          ? "正在检索 Graphon，并等待 DeepSeek 回答…"
          : turn.error || "上次请求已中断，可以重新提交此问题。",
        "hint",
      ),
    );
    return card;
  }
  const data = turn.data;
  const plain = data.answerFormat === "plain";
  const answer = data.mode === "graphon" ? {text: data.answer, cited: data.cited} : visibleAnswer(data);
  const content = element("div", plain ? data.answer : null, "answer-text");
  const refs = plain ? data.evidence.map((_, i) => i + 1) : answer.cited;
  const details = element("details", null, "turn-sources");
  details.append(element("summary", (plain ? "召回证据" : "引用来源") + "（" + refs.length + "）"));
  for (const i of refs)
    details.append(sourceCard(data.evidence[i - 1], i, turn.id));
  if (!plain) {
    let offset = 0;
    for (const match of answer.text.matchAll(/\[(\d+)\]/g)) {
      content.append(answer.text.slice(offset, match.index));
      if (!answer.cited.includes(Number(match[1]))) {
        content.append(match[0]);
        offset = match.index + match[0].length;
        continue;
      }
      const button = element("button", match[0], "cite");
      button.setAttribute("aria-label", "查看来源 " + match[1]);
      button.onclick = () => {
        details.open = true;
        $("source-" + turn.id + "-" + match[1])?.focus();
      };
      content.append(button);
      offset = match.index + match[0].length;
    }
    content.append(answer.text.slice(offset));
  }
  card.append(content);
  if (refs.length) card.append(details);
  const notices = [...new Set(data.warnings.map((w) => w.message || w.code))]
    .filter((warning) => warning && !answer.text.includes(warning));
  if (notices.length) card.append(element("small", notices.join(" ")));
  return card;
}

const pending = new Map();
let currentChat;
let activeId;
let accountId;
let renderSequence = 0;
let draftTimer;
let draftSave = Promise.resolve();
let askPoll;

function mobileList(open) {
  $("chat-sidebar").classList.toggle("expanded", open);
  $("toggle-chats").setAttribute("aria-expanded", String(open));
}
$("toggle-chats").onclick = () => mobileList(!$("chat-sidebar").classList.contains("expanded"));

async function renderChats({ preserveDraft = false } = {}) {
  const sequence = ++renderSequence;
  let list = await chats.list();
  if (sequence !== renderSequence) return;
  if (!list.length) list = [await chats.create()];
  if (sequence !== renderSequence) return;
  const selected = list.find((c) => c.id === activeId) || list[0];
  const chat = await chats.open(selected.id);
  if (sequence !== renderSequence) return;
  const same = currentChat?.id === chat.id;
  activeId = chat.id;
  currentChat = chat;
  localStorage.setItem("folio.lastChat." + accountId, activeId);
  $("chat-title").textContent = chat.title;
  $("chat-list").replaceChildren();
  for (const c of list) {
    const b = element("button", c.title);
    b.setAttribute("aria-current", c.id === activeId ? "page" : "false");
    b.onclick = async () => {
      $("send").disabled = true;
      await flushDraft();
      activeId = c.id;
      mobileList(false);
      renderChats().catch(failChat);
    };
    $("chat-list").append(b);
  }
  $("turns").replaceChildren(...chat.turns.map(drawTurn));
  if (!same || !preserveDraft) $("question").value = chat.draft || "";
  const busy = chat.turns.some((t) => t.state === "running");
  $("send").disabled = busy || [...pending.values()].includes(activeId);
  clearTimeout(askPoll);
  if (busy) askPoll = setTimeout(() => renderChats({ preserveDraft: true }).catch(failChat), 1500);
  drawScope();
}

function failChat(err) {
  notice("聊天操作失败 · " + err.message);
}

async function newChat() {
  $("send").disabled = true;
  await flushDraft();
  const c = await chats.create();
  activeId = c.id;
  mobileList(false);
  await renderChats();
}

async function selectFile(f) {
  $("send").disabled = true;
  try {
    await chats.change(activeId, { file: f ? { key: f.key, version: f.version } : null });
  } finally {
    await renderChats({ preserveDraft: true });
  }
}

async function selectScope(scope) {
  $("send").disabled = true;
  try {
    await chats.change(activeId, { scope });
  } finally {
    await renderChats({ preserveDraft: true });
  }
}

$("scope").onchange = () => {
  const value = $("scope").value;
  const file = files.find((f) => f.key === value);
  (file ? selectFile(file) : selectScope(value || "all")).catch(failChat);
};
$("ask-atm-bench").onclick = async () => {
  try {
    await chatReady;
    await selectScope("atm-bench");
    location.hash = "ask";
    $("question").focus();
  } catch (err) {
    failChat(err);
  }
};
$("new-chat").onclick = () => newChat().catch(failChat);
$("rename-chat").onclick = async () => {
  if (!currentChat) return;
  const title = prompt("聊天名称", currentChat.title)?.trim().slice(0, 100);
  if (!title) return;
  try {
    await chats.change(activeId, { title });
    await renderChats({ preserveDraft: true });
  } catch (err) {
    failChat(err);
  }
};
$("delete-chat").onclick = async () => {
  if (!currentChat || !confirm("删除「" + currentChat.title + "」及其中的聊天记录？")) return;
  try {
    clearTimeout(draftTimer);
    await chats.remove(activeId);
    await renderChats();
  } catch (err) {
    failChat(err);
  }
};

function saveDraft(id, draft) {
  draftSave = draftSave.then(() => chats.change(id, { draft })).catch(failChat);
  return draftSave;
}

async function flushDraft() {
  if (draftTimer) {
    clearTimeout(draftTimer);
    draftTimer = undefined;
    if (currentChat && $("question").value !== (currentChat.draft || "")) {
      await saveDraft(currentChat.id, $("question").value);
    }
  }
  await draftSave;
}

$("question").oninput = () => {
  clearTimeout(draftTimer);
  const chat = currentChat?.id;
  const value = $("question").value;
  if (!chat) return;
  draftTimer = setTimeout(() => {
    draftTimer = undefined;
    saveDraft(chat, value);
  }, 350);
};

$("ask-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const value = $("question").value;
  const question = currentChat?.scope === "atm-bench" ? value : value.trim();
  if (!question.trim() || !currentChat || $("send").disabled) return;
  const chat = activeId;
  const id = chats.id();
  pending.set(id, chat);
  $("send").disabled = true;
  const card = drawTurn({ id, question, state: "running" });
  $("turns").append(card);
  clearTimeout(draftTimer);
  draftTimer = undefined;
  $("question").value = "";
  try {
    await draftSave;
    const data = await api("ask", { chat, id, question });
    if (activeId === chat && card.isConnected) card.replaceWith(drawTurn({ id, question, data }));
  } catch (err) {
    const failed = drawTurn({ id, question, error: err.message });
    if (activeId === chat && card.isConnected) card.replaceWith(failed);
    notice(err.message);
  } finally {
    pending.delete(id);
    await renderChats({ preserveDraft: true }).catch(failChat);
  }
};

$("import-chat").onclick = () => $("import-chat-file").click();
$("import-chat-file").onchange = async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  try {
    if (file.size > 8 * 1024 * 1024) throw Error("单批历史导入上限为 8 MiB。");
    const result = await api("chats/import", JSON.parse(await file.text()));
    notice(`已导入 ${result.imported} 个聊天，跳过 ${result.skipped} 个重复聊天，${result.held} 条旧回答待核实。`);
    await renderChats({ preserveDraft: true });
  } catch (err) {
    failChat(err);
  }
};

async function initialize() {
  try {
    const user = await api("account");
    accountId = user.id;
    hasAtmBench = user.atmBench;
    atmBenchModel = user.atmBenchModel;
    $("atm-bench-library").hidden = !hasAtmBench;
    $("account-name").textContent = user.username;
    $("login-screen").hidden = true;
    $("workspace-nav").hidden = false;
    $("workspace").hidden = false;
    activeId = localStorage.getItem("folio.lastChat." + accountId);
    await Promise.all([renderChats(), refresh()]);
  } catch (err) {
    if (accountId) failChat(err);
    else $("login-screen").hidden = false;
  }
}

$("login-form").onsubmit = async (ev) => {
  ev.preventDefault();
  $("login-submit").disabled = true;
  $("login-error").hidden = true;
  try {
    await api("login", { username: $("username").value, password: $("password").value });
    $("password").value = "";
    await initialize();
  } catch (err) {
    $("login-error").textContent = err.message;
    $("login-error").hidden = false;
  } finally {
    $("login-submit").disabled = false;
  }
};
$("logout").onclick = async () => {
  try {
    await flushDraft();
    await api("logout", {});
    location.reload();
  } catch (err) {
    notice(err.message);
  }
};
const chatReady = initialize();
