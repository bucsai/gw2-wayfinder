// The chat page. Key and session storage is in storage.js, answer rendering in answer.js, legendary plans in plan.js.
const $ = (id) => document.getElementById(id);
let apiKey = null;
let sessionId = null;

async function startSession(key) {
  const response = await fetch("/api/session", { method: "POST", headers: { "X-GW2-Key": key } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.detail || "Could not start a session."), { status: response.status });
  }
  apiKey = key;
  sessionId = data.session_id;
  saveSessionId(key, sessionId);
  setKeyLabel(key, data.account);
  return data;
}

function post(path, body, key = apiKey) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-GW2-Key": key },
    body: JSON.stringify({ session_id: sessionId, ...body }),
  });
}

// Load the chat of an earlier session in this tab. Returns false if the session has expired.
async function resumeSession(key, id) {
  const response = await post("/api/history", { session_id: id }, key);
  if (!response.ok) return false;
  const { account, messages } = await response.json();
  apiKey = key;
  sessionId = id;
  setKeyLabel(key, account);
  showMessages(messages);
  return true;
}

// Also called by the Chats menu in menus.js.
function showMessages(messages) {
  $("messages").replaceChildren();
  for (const { role, text, transcript, rating, plans } of messages) {
    if (role === "user") addMessage("user").textContent = text;
    else {
      const reply = addMessage("assistant");
      for (const plan of plans ?? []) addPlan(reply, plan);
      render(reply, text);
      if (transcript) reply.after(ratingButtons(transcript, rating));
    }
  }
  $("message").placeholder = messages.length ? "" : "Ask about the game or your account";
}

function showChat() {
  $("key-form").hidden = true;
  $("chat").hidden = false;
  renderKeys();
  renderChats();
  $("message").focus();
}

// Called by the Chats menu in menus.js.
function answering() {
  return $("chat-form").querySelector("button").disabled;
}

// An assistant message has a "Wayfinder" label and the answer below it.
function addMessage(cls) {
  const div = document.createElement("div");
  div.className = `message ${cls} panel`;
  if (cls === "assistant") div.innerHTML = '<div class="who">Wayfinder</div><div class="answer"></div>';
  $("messages").append(div);
  return div;
}

function render(reply, markdown) {
  renderAnswer(reply.querySelector(".answer"), markdown);
}

function addPlan(reply, plan) {
  reply.querySelector(".answer").before(planWidget(plan));
}

// Sends a question, such as one from a plan step's Ask button.
function askAbout(message) {
  if (answering()) return;
  $("message").value = message;
  $("chat-form").requestSubmit();
}

const TOOL_STATUS = {
  account_overview: "Checking your account…",
  list_characters: "Checking your characters…",
  character_details: "Opening the Hero panel…",
  wallet: "Checking your wallet…",
  find_in_account: "Searching your bank and inventories…",
  trading_post_orders: "Checking your Trading Post orders…",
  achievement_progress: "Opening the Achievements panel…",
  wizards_vault: "Opening the Wizard's Vault…",
  weekly_clears: "Checking your weekly clears…",
  list_legendaries: "Opening the Legendary Armory…",
  plan_legendary: "Planning your legendary…",
  item_sources: "Checking vendors and achievements…",
  get_items: "Looking up items…",
  get_prices: "Checking Trading Post prices…",
  get_recipes: "Checking recipes…",
  get_achievements: "Looking up achievements…",
  get_specializations: "Checking trait lines…",
  get_skills: "Looking up skills…",
  wiki_search: "Searching the wiki…",
  wiki_page: "Reading the wiki…",
};

function setStatus(text) {
  $("status").hidden = !text;
  $("status").textContent = text || "";
}

async function postChat(message) {
  return post("/api/chat", { message, record: $("record").checked });
}

async function send(message) {
  addMessage("user").textContent = message;
  const reply = addMessage("assistant");
  setStatus("Wayfinding…");

  let response = await postChat(message);
  if (response.status === 401) {
    // The session expired. Start a new one; earlier messages are no longer known to the assistant.
    await startSession(apiKey);
    response = await postChat(message);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    reply.append(errorText(data.detail || "Something went wrong."));
    return;
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let markdown = "";
  let pending = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    pending += value;
    const lines = pending.split("\n");
    pending = lines.pop();
    for (const line of lines.filter(Boolean)) {
      const event = JSON.parse(line);
      if (event.text) {
        markdown += event.text;
        render(reply, markdown);
        setStatus("");
      } else if (event.plan) {
        addPlan(reply, event.plan);
      } else if (event.tool) {
        setStatus(TOOL_STATUS[event.tool] || "Wayfinding…");
      } else if (event.error) {
        reply.append(errorText(event.error));
      } else if (event.transcript) {
        reply.after(ratingButtons(event.transcript));
        renderChats();
      }
    }
  }
}

// 👍/👎 for a kept answer. Clicking the selected one again clears it.
function ratingButtons(transcriptId, selected = null) {
  const div = document.createElement("div");
  div.className = "rating";
  for (const [value, label, title] of [["up", "👍", "Good answer"], ["down", "👎", "Bad answer"]]) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.setAttribute("aria-pressed", String(value === selected));
    button.addEventListener("click", async () => {
      const rating = button.getAttribute("aria-pressed") === "true" ? null : value;
      const response = await post("/api/rating", { transcript_id: transcriptId, rating }).catch(() => null);
      if (!response?.ok) return;
      for (const b of div.children) b.setAttribute("aria-pressed", String(b === button && rating !== null));
    });
    div.append(button);
  }
  return div;
}

function errorText(text) {
  const p = document.createElement("p");
  p.className = "error";
  p.textContent = text;
  return p;
}

$("key-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const key = $("key").value.trim();
  $("key-error").hidden = true;
  try {
    const { account } = await startSession(key);
    saveKey(key, account, $("remember").checked);
    history.replaceState(null, "", "/");
    showChat();
  } catch (err) {
    $("key-error").textContent = err.message;
    $("key-error").hidden = false;
  }
});

$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const button = $("chat-form").querySelector("button");
  const message = $("message").value.trim();
  if (!message || button.disabled) return;
  $("message").value = "";
  $("message").placeholder = "";
  button.disabled = true;
  try {
    await send(message);
  } catch {
    $("messages").lastChild.append(errorText("Connection lost. Please try again."));
  } finally {
    setStatus("");
    button.disabled = false;
    $("message").focus();
  }
});

$("message").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("chat-form").requestSubmit();
  }
});

async function resume(key) {
  // Hide the key form while the chat loads so it does not flash on reload.
  $("key-form").hidden = true;
  try {
    const id = loadSessionId(key);
    if (!(id && await resumeSession(key, id).catch(() => false))) await startSession(key);
    showChat();
  } catch (err) {
    if (err.status === 401) removeKey(key);
    renderKeys();
    $("key-form").hidden = false;
    $("key-error").textContent = err.message;
    $("key-error").hidden = false;
  }
}

// Transcript opt-in, remembered on this device.
try { $("record").checked = localStorage.getItem("record") === "1"; } catch {}
$("record").addEventListener("change", () => {
  try {
    if ($("record").checked) localStorage.setItem("record", "1");
    else localStorage.removeItem("record");
  } catch {}
});

// "?add" comes from "Add a key" in the header menu: show the key form even if a key is stored.
const stored = loadKey();
if (new URLSearchParams(location.search).has("add")) $("cancel-add").hidden = !stored;
else if (stored) resume(stored);
