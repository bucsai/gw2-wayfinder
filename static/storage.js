// Stored keys and chat sessions, shared by all pages.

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
