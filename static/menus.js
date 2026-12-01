// The Keys and Chats menus in the header. Uses storage.js; on the chat page also app.js.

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
