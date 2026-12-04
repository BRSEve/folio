"use strict";
const button = document.getElementById("export");
const status = document.getElementById("export-status");

function readChats() {
  return new Promise((resolve, reject) => {
    const opening = indexedDB.open("folio.conversations");
    opening.onupgradeneeded = () => opening.transaction.abort();
    opening.onerror = () => reject(Error("此来源没有可读取的旧聊天。"));
    opening.onsuccess = () => {
      const db = opening.result;
      if (!db.objectStoreNames.contains("chats")) {
        db.close();
        resolve([]);
        return;
      }
      const tx = db.transaction("chats", "readonly");
      const list = tx.objectStore("chats").getAll();
      tx.oncomplete = () => { db.close(); resolve(list.result); };
      tx.onabort = () => { db.close(); reject(Error("无法读取旧聊天。")); };
    };
  });
}

button.onclick = async () => {
  button.disabled = true;
  try {
    const chats = await readChats();
    if (!chats.length) throw Error("此来源没有可导出的旧聊天。");
    const url = URL.createObjectURL(new Blob([JSON.stringify(chats)], { type: "application/json" }));
    const link = document.createElement("a");
    link.download = "folio-old-chats.json";
    link.href = url;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = `已导出 ${chats.length} 个聊天。`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
