// Renders an answer's markdown: sanitized HTML, tables wrapped so they scroll, and coin amounts shown as coins.

// Coin amounts as the tools write them: 12g 48s 30c, 48s 30c, 69s, 30c. A lone silver or copper amount is formatted
// only in table cells, since "10s" in text is more often seconds.
const COINS = /(?<![\w.,])(?:(\d[\d,]*)g(?: (\d{1,2})s)?(?: (\d{1,2})c)?|(\d{1,2})s(?: (\d{1,2})c)?|(\d{1,2})c)(?!\w)/g;
const COIN_NAMES = { g: "gold", s: "silver", c: "copper" };

function renderAnswer(div, markdown) {
  div.innerHTML = DOMPurify.sanitize(marked.parse(markdown));
  for (const table of div.querySelectorAll("table")) {
    const wrapper = document.createElement("div");
    wrapper.className = "table";
    table.replaceWith(wrapper);
    wrapper.append(table);
  }
  formatCoins(div);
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
