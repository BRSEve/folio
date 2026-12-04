"use strict";
const chats = {
  id: () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join(""),
  create: () => api("chats", {}),
  list: () => api("chats"),
  open: (id) => api("chats/" + id),
  change: (id, changes) => api("chats/" + id, changes),
  remove: (id) => api("chats/" + id, undefined, "DELETE"),
};
