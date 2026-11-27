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
async function api(path, body) {
  const options =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        };
  const response = await fetch("/api/" + path, options);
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
  ready: "已索引",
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
function sourceUrl(item) {
  return (
    "/api/source?" +
    new URLSearchParams({ key: item.key, version: item.version })
  );
}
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
    const status = element("div");
    status.append(
      element("span", states[f.state] || f.state, "state " + f.state),
    );
    if (f.error) status.append(element("small", f.error, "row-error"));
    const actions = element("div", null, "actions");
    if (/\.mp4$/i.test(f.name)) {
      const people = element("button", "出镜人物", "small-action");
      people.onclick = () => showPeople(f);
      actions.append(people);
    }
    if (canAsk(f)) {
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
    }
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
      if (!window.confirm("确定从 Graphon 文件库移除“" + f.name + "”？"))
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
    actions.append(download, remove);
    for (const child of [
      title,
      status,
      sizeLabel(f.size),
      new Date(f.created).toLocaleDateString("zh-CN"),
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
function canAsk(f) {
  return (
    (readable(f) && f.size <= 96000) ||
    /\.(png|jpg|jpeg|webp|mp4|webm|mov)$/i.test(f.name)
  );
}
function drawScope() {
  const selected = currentChat?.file;
  const scope = $("scope");
  scope.replaceChildren(new Option("全库 · Graphon 混合检索", ""));
  for (const f of files.filter(canAsk)) scope.add(new Option(f.name, f.key));
  if (selected) {
    if (!files.some((f) => f.key === selected.key))
      scope.add(new Option(selected.name + "（原选择）", selected.key));
    scope.value = selected.key;
  }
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
async function uploadFiles(batch) {
  for (const file of batch) {
    const status = element("div", file.name + " · 正在准备上传…");
    $("uploads").append(status);
    try {
      if (!file.size || file.size > 104857600)
        throw new Error("请选择 1 字节至 100 MiB 的文件。");
      const signed = await api("uploads", {
        name: file.name,
        size: file.size,
        mime: file.type || "application/octet-stream",
      });
      status.textContent = file.name + " · 正在上传到 Graphon…";
      const headers = new Headers(signed.headers);
      // The browser supplies the byte length of the Blob itself.
      headers.delete("content-length");
      headers.delete("host");
      const sent = await fetch(signed.url, {
        method: "PUT",
        headers,
        body: file,
        credentials: "omit",
      });
      if (!sent.ok)
        throw new Error("Graphon 上传失败（HTTP " + sent.status + "）。");
      status.textContent = file.name + " · 上传完成";
      await refresh();
      setTimeout(() => status.remove(), 5000);
    } catch (e) {
      status.textContent = file.name + " · " + e.message;
    }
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
  if (span.unit === "image") return "原图";
  if (span.unit === "seconds") return span.start + "–" + span.end + " 秒";
  if (span.unit === "chars")
    return "字符 " + span.start + "–" + span.end + "（末位不含）";
  return "整份文件";
}
function sourceCard(s, id, turnId) {
  const entry = element("div", null, "source");
  entry.id = "source-" + turnId + "-" + id;
  entry.tabIndex = -1;
  const link = element("a", "下载此版本原件 ↗");
  link.href = sourceUrl(s);
  entry.append(
    element("strong", "[" + id + "] " + s.name),
    element("small", locationLabel(s.span)),
    element("blockquote", s.text),
    link,
  );
  if (/\.txt$/i.test(s.name)) {
    const open = element("a", "打开原文");
    open.href = sourceUrl(s) + "&view=text";
    open.target = "_blank";
    open.rel = "noopener";
    entry.append("　", open);
  }
  const video = /\.(mp4|webm|mov)$/i.test(s.name);
  if (video || /\.(jpg|jpeg|png|webp)$/i.test(s.name)) {
    const time = ["frame", "seconds"].includes(s.span.unit) ? s.span.start : 0;
    const open = element(
      "button",
      video ? "播放引用片段" : "查看原图",
      "small-action",
    );
    open.onclick = () => {
      const player =
        entry.querySelector("img,video") || element(video ? "video" : "img");
      player.className = "preview";
      if (video) {
        player.controls = true;
        player.playsInline = true;
        if (!player.hasAttribute("src"))
          player.src = sourceUrl(s) + "&view=media#t=" + time;
        if (player.readyState >= 1) player.currentTime = time;
        player.play().catch(() => {});
      } else {
        player.alt = s.name;
        player.src = sourceUrl(s) + "&view=media";
      }
      player.onerror = () => {
        if (!entry.querySelector(".media-error"))
          entry.append(
            element(
              "p",
              "浏览器无法预览此版本，请尝试下载原件。",
              "media-error",
            ),
          );
      };
      entry.append(player);
    };
    entry.append("　", open);
  }
  return entry;
}

function drawTurn(turn) {
  const card = element("article", null, "reply");
  card.append(element("h3", turn.question));
  if (!turn.data) {
    card.append(
      element(
        "p",
        pending.has(turn.id)
          ? "正在读取证据并回答…"
          : turn.error || "上次请求已中断，可以重新提交此问题。",
        "hint",
      ),
    );
    return card;
  }
  const data = turn.data;
  const content = element("div", null, "answer-text");
  const details = element("details", null, "turn-sources");
  details.append(element("summary", "引用来源（" + data.cited.length + "）"));
  for (const i of data.cited)
    details.append(sourceCard(data.evidence[i - 1], i, turn.id));
  const others = data.evidence
    .map((s, i) => [s, i + 1])
    .filter(([, i]) => !data.cited.includes(i));
  if (others.length) {
    const more = element("details", null, "other-sources");
    more.append(
      element("summary", "其他已读取的证据（" + others.length + "）"),
    );
    for (const [s, i] of others) more.append(sourceCard(s, i, turn.id));
    details.append(more);
  }
  let offset = 0;
  for (const match of data.answer.matchAll(/\[(\d+)\]/g)) {
    content.append(data.answer.slice(offset, match.index));
    const button = element("button", match[0], "cite");
    button.setAttribute("aria-label", "查看来源 " + match[1]);
    button.onclick = () => {
      details.open = true;
      $("source-" + turn.id + "-" + match[1])?.focus();
    };
    content.append(button);
    offset = match.index + match[0].length;
  }
  content.append(data.answer.slice(offset));
  card.append(content, details);
  if (data.warnings.length)
    card.append(
      element(
        "small",
        [...new Set(data.warnings.map((w) => w.message || w.code))].join(" "),
      ),
    );
  return card;
}

const pending = new Map();
let currentChat;
let activeId;
let renderSequence = 0;
function mobileList(open) {
  $("chat-sidebar").classList.toggle("expanded", open);
  $("toggle-chats").setAttribute("aria-expanded", String(open));
}
$("toggle-chats").onclick = () =>
  mobileList(!$("chat-sidebar").classList.contains("expanded"));
async function renderChats() {
  const sequence = ++renderSequence;
  const list = await chats.list();
  if (sequence !== renderSequence) return;
  currentChat = list.find((c) => c.id === activeId) || list[0];
  if (!currentChat) {
    await newChat();
    return;
  }
  activeId = currentChat.id;
  localStorage.setItem("folio.lastChat", activeId);
  $("chat-title").textContent = currentChat.title;
  $("chat-list").replaceChildren();
  for (const c of list) {
    const b = element("button", c.title);
    b.setAttribute("aria-current", c.id === activeId ? "page" : "false");
    b.onclick = () => {
      activeId = c.id;
      mobileList(false);
      renderChats().catch(failChat);
    };
    $("chat-list").append(b);
  }
  $("turns").replaceChildren(...currentChat.turns.map(drawTurn));
  $("question").value = currentChat.draft || "";
  $("send").disabled = [...pending.values()].includes(activeId);
  drawScope();
}
function failChat(err) {
  notice("聊天保存或读取失败：" + err.message);
}
async function newChat() {
  const c = await chats.create();
  activeId = c.id;
  mobileList(false);
  await renderChats();
}
async function selectFile(f) {
  await chats.change(activeId, (c) => {
    c.file = f ? { key: f.key, name: f.name, version: f.version } : null;
  });
  await renderChats();
}
$("scope").onchange = () =>
  selectFile(files.find((f) => f.key === $("scope").value)).catch(failChat);
$("new-chat").onclick = () => newChat().catch(failChat);
$("rename-chat").onclick = async () => {
  if (!currentChat) return;
  const title = prompt("聊天名称", currentChat.title)?.trim().slice(0, 100);
  if (!title) return;
  try {
    await chats.change(activeId, (c) => {
      c.title = title;
    });
    await renderChats();
  } catch (err) {
    failChat(err);
  }
};
$("delete-chat").onclick = async () => {
  if (
    !currentChat ||
    !confirm("删除「" + currentChat.title + "」及其中的聊天记录？")
  )
    return;
  try {
    await chats.remove(activeId);
    await renderChats();
  } catch (err) {
    failChat(err);
  }
};
$("question").oninput = () => {
  const draft = $("question").value;
  if (activeId)
    chats
      .change(activeId, (c) => {
        c.draft = draft;
      })
      .catch(failChat);
};
$("ask-form").onsubmit = async (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  if (!question || !currentChat || $("send").disabled) return;
  const chatId = activeId,
    id = chats.id();
  pending.set(id, chatId);
  $("send").disabled = true;
  let body;
  try {
    await chats.change(chatId, (c) => {
      const history = c.turns
        .filter((t) => t.data)
        .slice(-8)
        .flatMap((t) => [
          { role: "user", content: t.question },
          { role: "assistant", content: t.data.answer.slice(0, 4000) },
        ]);
      body = {
        question,
        key: c.file?.key || null,
        version: c.file?.version || null,
        history,
      };
      if (c.title === "新聊天" && !c.turns.length)
        c.title = question.slice(0, 32);
      c.turns.push({ id, question });
      c.draft = "";
    });
    if (!body) return;
    await renderChats();
    let data, error;
    try {
      data = await api("ask", body);
    } catch (err) {
      error = err.message;
    }
    await chats.change(chatId, (c) => {
      const turn = c.turns.find((t) => t.id === id);
      if (turn) Object.assign(turn, { data, error });
    });
  } catch (err) {
    failChat(err);
  } finally {
    pending.delete(id);
    renderChats().catch(failChat);
  }
};
const chatReady = (async () => {
  activeId = localStorage.getItem("folio.lastChat");
  await renderChats();
})().catch(failChat);
refresh();
