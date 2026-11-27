"use strict";
// Each read-modify-write is one IndexedDB transaction, including late replies.
const chats = (() => {
  let opening;
  function database() {
    if (!opening)
      opening = new Promise((resolve, reject) => {
        const req = indexedDB.open("folio.conversations", 1);
        req.onupgradeneeded = () =>
          req.result.createObjectStore("chats", { keyPath: "id" });
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
    return opening;
  }
  async function transaction(mode, run) {
    const db = await database();
    return new Promise((resolve, reject) => {
      const tx = db.transaction("chats", mode);
      const req = run(tx.objectStore("chats"));
      tx.oncomplete = () => resolve(req.result);
      tx.onabort = () => reject(tx.error || Error("未能保存更改"));
    });
  }
  const id = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
      n.toString(16).padStart(2, "0"),
    ).join("");
  return {
    id,
    async create() {
      const c = {
        id: id(),
        title: "新聊天",
        file: null,
        draft: "",
        turns: [],
        updated: Date.now(),
      };
      await transaction("readwrite", (store) => store.add(c));
      return c;
    },
    async list() {
      const rows = await transaction("readonly", (store) => store.getAll());
      return rows.sort((a, b) => b.updated - a.updated);
    },
    change(key, modify) {
      return transaction("readwrite", (store) => {
        const req = store.get(key);
        req.onsuccess = () => {
          const c = req.result;
          if (c) {
            modify(c);
            c.updated = Date.now();
            store.put(c);
          }
        };
        return req;
      });
    },
    remove(key) {
      return transaction("readwrite", (store) => store.delete(key));
    },
  };
})();
