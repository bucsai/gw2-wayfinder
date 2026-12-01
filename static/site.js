// Shared by all pages: the stored keys and chat sessions, the header menus and the light/dark theme.
// Loaded without defer so data-theme is set before the page paints.

const KEYS_NAME = "gw2-keys"; // [{key, label}]: in localStorage if remembered, else in sessionStorage
const ACTIVE_NAME = "gw2-active"; // sessionStorage: the key this tab uses
const SESSIONS_NAME = "gw2-sessions"; // sessionStorage: key -> chat session id

function storage(name) {
  try { return window[name]; } catch { return null; }
}

function readJSON(store, name, fallback) {
  try { return JSON.parse(storage(store).getItem(name)) ?? fallback; } catch { return fallback; }
}

function writeJSON(store, name, value) {
  try { storage(store).setItem(name, JSON.stringify(value)); } catch {}
}

// Earlier versions kept a single key in "gw2-key" and its chat in "gw2-session".
(() => {
  try {
    let session = sessionStorage.getItem("gw2-session");
    // The old code used the remembered key first, so its chat belongs to that one.
    for (const store of ["localStorage", "sessionStorage"]) {
      const key = storage(store)?.getItem("gw2-key");
      if (!key) continue;
      const list = readJSON(store, KEYS_NAME, []);
      if (!list.some((entry) => entry.key === key)) writeJSON(store, KEYS_NAME, [...list, { key, label: null }]);
      storage(store).removeItem("gw2-key");
      if (!sessionStorage.getItem(ACTIVE_NAME)) sessionStorage.setItem(ACTIVE_NAME, key);
      if (session) writeJSON("sessionStorage", SESSIONS_NAME, { [key]: session });
      session = null;
    }
    sessionStorage.removeItem("gw2-session");
  } catch {}
})();

// All stored keys, the ones added in this browser session first.
function listKeys() {
  return [
    ...readJSON("sessionStorage", KEYS_NAME, []).map((entry) => ({ ...entry, remember: false })),
    ...readJSON("localStorage", KEYS_NAME, []).map((entry) => ({ ...entry, remember: true })),
  ];
}

function keyLabel(entry) {
  return entry.label || `Key ending ${entry.key.slice(-4)}`;
}

function activeEntry() {
  const keys = listKeys();
  const active = storage("sessionStorage")?.getItem(ACTIVE_NAME);
  return keys.find((entry) => entry.key === active) || keys[0] || null;
}

function loadKey() {
  return activeEntry()?.key || null;
}

function setActiveKey(key) {
  try { sessionStorage.setItem(ACTIVE_NAME, key); } catch {}
}

function updateKeys(change) {
  for (const store of ["sessionStorage", "localStorage"]) {
    writeJSON(store, KEYS_NAME, change(readJSON(store, KEYS_NAME, []), store));
  }
}

// Adds the key and makes it the active one. A new key for an account that is already stored replaces the old one.
function saveKey(key, label, remember) {
  const target = remember ? "localStorage" : "sessionStorage";
  updateKeys((list, store) => {
    list = list.filter((entry) => entry.key !== key && !(label && entry.label === label));
    return store === target ? [{ key, label }, ...list] : list;
  });
  setActiveKey(key);
}

function setKeyLabel(key, label) {
  updateKeys((list) => list.map((entry) => (entry.key === key ? { ...entry, label } : entry)));
}

function removeKey(key) {
  updateKeys((list) => list.filter((entry) => entry.key !== key));
  const sessions = readJSON("sessionStorage", SESSIONS_NAME, {});
  delete sessions[key];
  writeJSON("sessionStorage", SESSIONS_NAME, sessions);
  try { if (sessionStorage.getItem(ACTIVE_NAME) === key) sessionStorage.removeItem(ACTIVE_NAME); } catch {}
}

// The chat session id is kept per key and tab, so the chat can be loaded again after a reload or a switch.
function loadSessionId(key) {
  return readJSON("sessionStorage", SESSIONS_NAME, {})[key];
}

function saveSessionId(key, id) {
  writeJSON("sessionStorage", SESSIONS_NAME, { ...readJSON("sessionStorage", SESSIONS_NAME, {}), [key]: id });
}

// The "Keys" menu in the header. Switching, adding or removing the active key goes to the chat page.
function renderKeys() {
  const menu = document.getElementById("keys");
  const keys = listKeys();
  menu.hidden = !keys.length;
  const active = activeEntry();
  const list = document.getElementById("key-list");
  list.replaceChildren(...keys.map((entry) => {
    const item = document.createElement("li");
    const isActive = entry.key === active?.key;
    const name = document.createElement("button");
    name.type = "button";
    name.className = "choice";
    name.textContent = keyLabel(entry);
    if (isActive) name.setAttribute("aria-current", "true");
    name.addEventListener("click", () => {
      if (isActive && location.pathname === "/") return void (menu.open = false);
      setActiveKey(entry.key);
      location.href = "/";
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "×";
    remove.setAttribute("aria-label", `Remove ${keyLabel(entry)}`);
    remove.title = "Remove key";
    remove.addEventListener("click", () => {
      removeKey(entry.key);
      if (isActive) location.href = "/";
      else renderKeys();
    });
    item.append(name, remove);
    return item;
  }));
}

// The "Chats" menu in the header: the user's kept chats by title. A chat's messages reach the model only when the
// user opens it. Uses this tab's session, so it is hidden until the chat page has started one.
function chatRequest(path, body = {}) {
  const key = loadKey();
  const sessionId = key && loadSessionId(key);
  if (!sessionId) return Promise.resolve(null);
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-GW2-Key": key },
    body: JSON.stringify({ session_id: sessionId, ...body }),
  }).catch(() => null);
}

const onChatPage = () => location.pathname === "/" && typeof showMessages === "function";
const busy = () => onChatPage() && typeof answering === "function" && answering();

async function renderChats() {
  const menu = document.getElementById("chats");
  const response = await chatRequest("/api/chats");
  menu.hidden = !response?.ok;
  if (menu.hidden) return;
  const { current, chats } = await response.json();
  document.getElementById("no-chats").hidden = chats.length > 0;
  document.getElementById("delete-chats").hidden = !chats.length;
  document.getElementById("chat-list").replaceChildren(...chats.map(({ id, title, time }) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "choice";
    button.textContent = title;
    if (id === current) button.setAttribute("aria-current", "true");
    const date = document.createElement("small");
    date.textContent = new Date(time * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
    button.append(date);
    button.addEventListener("click", () => openChat(id));
    item.append(button);
    return item;
  }));
}

// Opens a kept chat, or a new one when id is null. On other pages, the chat page then shows it.
async function openChat(id) {
  document.getElementById("chats").open = false;
  if (busy()) return;
  const response = await chatRequest("/api/chats/open", { chat_id: id });
  if (!response?.ok) return;
  if (!onChatPage()) return void (location.href = "/");
  showMessages((await response.json()).messages);
  renderChats();
  document.getElementById("message").focus();
}

async function deleteChats() {
  document.getElementById("chats").open = false;
  if (busy() || !confirm("Delete all your kept chats? This cannot be undone.")) return;
  const response = await chatRequest("/api/chats/delete");
  if (!response?.ok) return;
  if (onChatPage()) showMessages([]);
  renderChats();
}

// Theme: follows the system theme until the user picks one; the choice is kept in localStorage.
(() => {
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");

  try {
    const stored = localStorage.getItem("theme");
    if (stored === "light" || stored === "dark") root.dataset.theme = stored;
  } catch {}

  const current = () => root.dataset.theme || (system.matches ? "dark" : "light");

  function sync() {
    const mode = current();
    const button = document.getElementById("theme");
    if (button) {
      button.dataset.mode = mode;
      button.setAttribute("aria-label", mode === "dark" ? "Switch to light theme" : "Switch to dark theme");
      button.title = button.getAttribute("aria-label");
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(document.body).backgroundColor;
  }

  function toggle() {
    const next = current() === "dark" ? "light" : "dark";
    const systemMode = system.matches ? "dark" : "light";
    try {
      // Picking the system theme again goes back to following the system.
      if (next === systemMode) localStorage.removeItem("theme");
      else localStorage.setItem("theme", next);
    } catch {}
    if (next === systemMode) delete root.dataset.theme;
    else root.dataset.theme = next;
    sync();
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("theme")?.addEventListener("click", toggle);
    sync();
  });
  system.addEventListener("change", sync);
})();

document.addEventListener("DOMContentLoaded", () => {
  const menus = document.querySelectorAll(".dropdown");
  renderKeys();
  renderChats();
  document.getElementById("add-key").addEventListener("click", () => { location.href = "/?add"; });
  document.getElementById("new-chat").addEventListener("click", () => openChat(null));
  document.getElementById("delete-chats").addEventListener("click", deleteChats);
  // composedPath, because removing an item re-renders the list and detaches the clicked button.
  document.addEventListener("click", (e) => {
    for (const menu of menus) if (!e.composedPath().includes(menu)) menu.open = false;
  });
  document.addEventListener("keydown", (e) => {
    for (const menu of menus) {
      if (e.key === "Escape" && menu.open) {
        menu.open = false;
        menu.querySelector("summary").focus();
      }
    }
  });
});
