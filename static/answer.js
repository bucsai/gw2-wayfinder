// Renders an answer's markdown: sanitized HTML, game icons, tables wrapped so they scroll, and coin amounts shown as
// coins.

// Coin amounts as the tools write them: 12g 48s 30c, 48s 30c, 69s, 30c. A lone silver or copper amount is formatted
// only in table cells, since "10s" in text is more often seconds.
const COINS = /(?<![\w.,])(?:(\d[\d,]*)g(?: (\d{1,2})s)?(?: (\d{1,2})c)?|(\d{1,2})s(?: (\d{1,2})c)?|(\d{1,2})c)(?!\w)/g;
const COIN_NAMES = { g: "gold", s: "silver", c: "copper" };

function renderAnswer(div, markdown) {
  div.innerHTML = DOMPurify.sanitize(marked.parse(markdown));
  for (const img of div.querySelectorAll("img")) {
    // Only game icons. A missing icon is left out instead of showing as broken.
    if (!(img.getAttribute("src") ?? "").startsWith("/icons/")) {
      img.remove();
      continue;
    }
    img.className = "icon";
    img.loading = "lazy";
    img.addEventListener("error", () => img.remove());
    placeIcon(img);
  }
  for (const table of div.querySelectorAll("table")) {
    alignNumbers(table);
    const wrapper = document.createElement("div");
    wrapper.className = "table";
    table.replaceWith(wrapper);
    wrapper.append(table);
  }
  for (const item of div.querySelectorAll("li")) makeTask(item);
  formatCoins(div);
}

// Shows checklist items, such as the steps of a legendary plan, as a tree. Items with sub-items get a toggle to hide
// them; done items start hidden.
function makeTask(item) {
  const box = item.querySelector(":scope > input[type=checkbox], :scope > p > input[type=checkbox]");
  if (!box) return;
  item.classList.add("task");
  const list = item.querySelector(":scope > ul");
  if (!list) return;
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "toggle";
  toggle.setAttribute("aria-label", "Show or hide the parts");
  const set = (open) => {
    list.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  };
  set(!box.checked);
  toggle.addEventListener("click", () => set(list.hidden));
  item.prepend(toggle);
}

// Puts an icon on the side of its name where the game shows it, and keeps them on one line. Currency icons follow
// the amount; a currency icon after a number marks an amount, which chat.css colors as in the game. Other icons
// precede the name.
function placeIcon(img) {
  const span = document.createElement("span");
  span.className = "with-icon";
  const currency = img.getAttribute("src").match(/^\/icons\/currency\/(\d+)\.png$/);
  const isContent = (node) => node.nodeType !== Node.TEXT_NODE || node.data.trim();
  const siblings = [...img.parentNode.childNodes];
  const index = siblings.indexOf(img);
  const before = siblings.slice(0, index).filter(isContent);
  const after = siblings.slice(index + 1).filter(isContent);
  // The model sometimes writes an icon on the wrong side. When the icon's only neighbor is the name, such as a bold
  // heading or a table cell, move it to the right side.
  const name = !currency && !after.length && before.length === 1 ? before[0]
    : currency && !before.length && after.length === 1 ? after[0] : null;
  if (name) {
    if (name.nodeType === Node.TEXT_NODE) name.data = name.data.trim();
    name.before(span);
    if (currency) span.append(name, " ", img);
    else span.append(img, " ", name);
    return;
  }
  img.replaceWith(span);
  span.append(img);
  const next = span.nextSibling;
  const prev = span.previousSibling;
  const prevText = prev?.nodeType === Node.TEXT_NODE ? prev.data : "";
  const nextText = next?.nodeType === Node.TEXT_NODE ? next.data : "";
  const amount = currency ? prevText.match(/\d[\d,.]*\s*$/) : null;
  const word = nextText.match(/^\s*\S+/);
  const prevWord = amount ?? (word ? null : prevText.match(/\S+\s*$/));
  if (amount) span.dataset.currency = currency[1];
  // One space between the icon and its word, however the model wrote it.
  if (prevWord) {
    span.prepend(prevWord[0].trimEnd() + " ");
    prev.data = prevText.slice(0, prevWord.index);
    if (/^[\p{L}\p{N}]/u.test(nextText)) next.data = " " + nextText;
  } else if (word) {
    span.append(" " + word[0].trimStart());
    next.data = nextText.slice(word[0].length);
  }
}

// Right-aligns columns of numbers, such as amounts and prices, as the game's wallet does. Columns the markdown
// aligns itself are left as they are.
function alignNumbers(table) {
  const rows = [...table.rows];
  const body = rows.filter((row) => row.parentElement.tagName !== "THEAD");
  for (let i = 0; i < (rows[0]?.cells.length ?? 0); i++) {
    const cells = body.map((row) => row.cells[i]).filter((cell) => cell?.textContent.trim());
    if (!cells.length || rows.some((row) => row.cells[i]?.hasAttribute("align"))) continue;
    if (!cells.every((cell) => /^\d/.test(cell.textContent.trim()))) continue;
    for (const row of rows) row.cells[i]?.setAttribute("align", "right");
  }
}

function formatCoins(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    if (node.parentElement.closest("code, pre")) continue;
    const inCell = Boolean(node.parentElement.closest("td"));
    const parts = [];
    let last = 0;
    for (const match of node.data.matchAll(COINS)) {
      const [, gold, silver, copper, onlySilver, silverCopper, onlyCopper] = match;
      const units = [["g", gold], ["s", silver ?? onlySilver], ["c", copper ?? silverCopper ?? onlyCopper]]
        .filter(([, value]) => value);
      if (units.length === 1 && units[0][0] !== "g" && !inCell) continue;
      parts.push(node.data.slice(last, match.index), coinsElement(units));
      last = match.index + match[0].length;
    }
    if (parts.length) node.replaceWith(...parts, node.data.slice(last));
  }
}

function coinsElement(units) {
  const span = document.createElement("span");
  span.className = "coins";
  for (const [unit, value] of units) {
    const coin = document.createElement("span");
    coin.className = `coin ${unit}`;
    coin.textContent = value;
    const name = document.createElement("span");
    name.className = "sr-only";
    name.textContent = ` ${COIN_NAMES[unit]}`;
    coin.append(name);
    span.append(coin);
  }
  return span;
}
