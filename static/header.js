// The header of all pages. Loaded right after the empty <header>, so it is there before the page paints.
// The menus are filled by menus.js. Also adds the ink-wash layer of the backdrop.
document.querySelector("header").innerHTML = `
  <h1><a href="/"><img src="logo.svg" alt=""><span>GW2 Wayfinder</span></a></h1>
  <div class="actions">
    <details id="chats" class="dropdown" hidden>
      <summary>Chats</summary>
      <div class="menu panel">
        <button type="button" id="new-chat" class="link">New chat</button>
        <ul id="chat-list"></ul>
        <p id="no-chats" class="empty">Kept chats are listed here.</p>
        <button type="button" id="delete-chats" class="link">Delete all kept chats</button>
      </div>
    </details>
    <details id="keys" class="dropdown" hidden>
      <summary>Keys</summary>
      <div class="menu panel">
        <ul id="key-list"></ul>
        <button type="button" id="add-key" class="link">Add a key</button>
      </div>
    </details>
    <button id="theme" type="button" aria-label="Switch theme"><svg class="sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg><svg class="moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z"/></svg></button>
  </div>
`;
document.querySelector("header").insertAdjacentHTML("beforebegin", '<div class="wash" aria-hidden="true"></div>');
