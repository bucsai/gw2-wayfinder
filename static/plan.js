// The legendary plan widget, drawn from the data of the plan_legendary tool: a header like an achievement, the totals,
// and the plan as a quest log. Each made part is a quest with its objectives in order: items to buy or get, parts
// made by other quests, then making it. The first quest that can be started is the next step. A toggle switches
// between the plans at instant-buy and buy-order prices, which can differ in what is crafted and what is bought.
// Coins come from answer.js, askAbout from app.js.

function planWidget(plan) {
  const { tree } = plan.instant;
  const currencyNames = Object.fromEntries([...plan.instant.totals, ...plan.order.totals].map((c) => [c.id, c.name]));
  const section = element("section", "plan");
  section.setAttribute("aria-label", `Plan for ${tree.name}`);

  const headSlot = element("div");
  const prices = element("div", "plan-prices");
  prices.setAttribute("role", "group");
  prices.setAttribute("aria-label", "Trading Post prices");
  let headTile = element("div");
  const head = withContent(element("div", "plan-head"), headTile, headSlot, prices);
  const totalsSlot = element("div", "table");
  const logSlot = element("div");
  const priceButtons = [["Instant buy", "instant"], ["Buy orders", "order"]].map(([label, mode]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.title = mode === "instant" ? "Buy from the lowest sell listing" : "Place buy orders at the highest current one";
    button.addEventListener("click", () => {
      priceButtons.forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
      const view = plan[mode];
      const done = view.quests.filter((q) => q.done).length;
      const next = tile(tree.id, done, view.quests.length, done === view.quests.length ? "done" : "");
      headTile.replaceWith(next);
      headTile = next;
      totalsSlot.replaceChildren(totalsTable(view.totals));
      logSlot.replaceChildren(...questLog(view, tree.name, currencyNames));
    });
    return button;
  });
  prices.append(...priceButtons);
  headSlot.append(element("div", "eyebrow", "Obtaining"), withContent(element("h3"), tree.name));
  section.append(head);
  if (plan.in_legendary_armory) section.append(element("p", "note", "It is already in your legendary armory."));
  section.append(totalsSlot, logSlot);
  priceButtons[0].click();
  for (const note of plan.notes ?? []) section.append(element("p", "note", note));
  return section;
}

// What the plan costs. With the wallet, also what is still missing.
function totalsTable(totals) {
  const table = element("table", "plan-totals");
  const known = totals.some((c) => c.have !== undefined);
  const value = (c, count) => (c.id === 1 ? gold(count) : amount(count, c.id, c.name));
  if (known) table.createTHead().append(cell("tr", cell("td"), cell("th", "Need"), cell("th", "Missing")));
  table.createTBody().append(...totals.map((c) => {
    const row = cell("tr", cell("th", c.name));
    row.append(cell("td", value(c, c.need)));
    if (known) {
      const missing = c.missing ? cell("td", "−", value(c, c.missing)) : cell("td", "✓");
      missing.className = c.missing ? "short" : "enough";
      row.append(missing);
    }
    return row;
  }));
  return table;
}

// The next step, then the other quests that can be started, the locked ones, everything to buy at once and the done
// ones. Quests are in recipe order with parts first, the order the owned items are counted in.
function questLog(view, goal, currencyNames) {
  const open = view.quests.filter((q) => !q.done);
  const available = open.filter((q) => !q.needs.length);
  const locked = open.filter((q) => q.needs.length);
  const done = view.quests.filter((q) => q.done);
  const quest = (q, expanded = false) => questItem(q, goal, currencyNames, expanded);
  const log = [];
  if (available.length) {
    log.push(withContent(element("div", "next"), element("div", "eyebrow", "Next step"), quest(available[0], true)));
  }
  if (available.length > 1) log.push(group("Available", available.slice(1).map((q) => quest(q)), true));
  if (locked.length) log.push(group("Locked", locked.map((q) => quest(q)), true));
  if (open.length) {
    const total = cost(Object.fromEntries(view.totals.map((c) => [c.id, c.need])), currencyNames);
    log.push(group("Buy everything at once", [shoppingList(view.shopping, currencyNames)], false, total));
  }
  if (done.length) log.push(group("Done", done.map((q) => quest(q)), false));
  return log;
}

// A group of quests under a header that folds it.
function group(label, content, open, extra) {
  const header = element("button");
  header.type = "button";
  const count = label === "Buy everything at once" ? "" : ` (${content.length})`;
  header.append(label + count);
  if (extra) header.append(extra);
  const body = withContent(element("div"), ...content);
  const set = (show) => {
    body.hidden = !show;
    header.setAttribute("aria-expanded", String(show));
  };
  set(open);
  header.addEventListener("click", () => set(body.hidden));
  return withContent(element("div", "group"), header, body);
}

// A quest: its tile, title, where and cost, and the objectives, which its title shows and hides.
function questItem(q, goal, currencyNames, expanded) {
  const locked = q.needs.length > 0;
  const status = q.done ? "done" : locked ? "locked" : "";
  const objectives = q.objectives.map((o) => objective(o, q, currencyNames));
  const finished = q.done ? q.objectives.length : q.objectives.filter((o) => o.have >= o.need).length;
  const item = element("div", `quest ${status}`);
  const body = element("div", "body");
  const title = element("button", "title", questTitle(q));
  title.type = "button";
  const list = withContent(element("ol"), ...objectives);
  const set = (show) => {
    list.hidden = !show;
    title.setAttribute("aria-expanded", String(show));
  };
  set(expanded && objectives.length > 0);
  if (objectives.length) title.addEventListener("click", () => set(list.hidden));
  const tags = element("div", "tags");
  if (q.how) tags.append(element("span", "", q.how));
  if (Object.keys(q.cost).length) tags.append(cost(q.cost, currencyNames));
  body.append(title, tags);
  if (locked) body.append(element("p", "needs", `Needs ${q.needs.join(", ")} first`));
  body.append(list);
  item.append(tile(q.id, finished, q.objectives.length, status), body);
  if (!status) {
    const count = q.need - q.have;
    item.append(askButton("Ask how to do this quest", `How do I make ${count} ${q.name} for ${goal}?`));
  }
  return item;
}

function questTitle(q) {
  const count = q.done ? q.need : q.need - q.have;
  const name = count > 1 ? `${count.toLocaleString()} ${q.name}` : q.name;
  return q.make === "exchange" ? `Exchange for ${name}` : `Craft ${name}`;
}

// An objective: a checkbox, what to do and where, and its cost and count. Parts that another quest makes wait on it.
function objective(o, q, currencyNames) {
  const missing = (o.need ?? 0) - (o.have ?? 0);
  const done = o.kind !== "make" && missing <= 0;
  const waiting = o.kind === "part" && !done;
  const li = element("li", done ? "done" : waiting ? "waiting" : "");
  const text = element("span");
  const where = (value) => text.append(" ", element("span", "where", value));
  const count = `${missing.toLocaleString()} ${o.name}`;
  if (o.kind === "buy") {
    text.append(`Buy ${count}`);
    where("Trading Post");
  } else if (o.kind === "vendor") {
    text.append(`Buy ${count} from ${o.where}`);
  } else if (o.kind === "get") {
    text.append(`Get ${count}`);
    if (o.where) where(o.where);
  } else if (o.kind === "part") {
    text.append(o.name);
    if (waiting) where("from its quest");
  } else {
    const how = { forge: "Combine them in the Mystic Forge", exchange: `Exchange them with ${q.source}` };
    text.append(how[q.make] ?? `Craft it as ${q.source}`);
  }
  const right = element("span", "count");
  if (o.cost && Object.keys(o.cost).length && !done) right.append(cost(o.cost, currencyNames));
  if (o.kind !== "make") {
    right.append(right.childNodes.length ? " · " : "", `${o.have.toLocaleString()}/${o.need.toLocaleString()}`);
  }
  li.append(element("span", "box", done ? "✓" : ""), text, right);
  const vendor = o.kind === "vendor" ? o.where : q.make === "exchange" && o.kind === "make" ? q.source : "";
  if (vendor) li.append(wikiLink(vendor));
  return li;
}

// The item's icon filled from the bottom by the share done, with the count over it.
function tile(id, done, all, status) {
  const box = element("div", `tile ${status}`);
  const share = all ? Math.round((done / all) * 100) : 0;
  const fill = element("div", share ? "fill" : "fill empty");
  fill.style.height = `${share}%`;
  box.append(icon("item", id, ""), fill, element("span", "num", status === "done" ? "✓" : `${done}/${all}`));
  return box;
}

// Every item to buy once, with its count over all steps. Vendors come first, so each is visited once, and the
// Trading Post last, since its prices change. Items by name within each. The totals above give the sum. Vendor rows
// link to the vendor's wiki page, which shows where the vendor is on a map.
function shoppingList(shopping, currencyNames) {
  const byName = (a, b) => a.name.localeCompare(b.name);
  const tradingPost = [...shopping.trading_post].sort(byName);
  const vendors = [...shopping.vendors].sort((a, b) => a.vendor.localeCompare(b.vendor) || byName(a, b));
  if (!tradingPost.length && !vendors.length) return element("p", "note", "Nothing left to buy.");
  const shop = element("table", "plan-totals plan-shopping");
  shop.createTHead().append(cell("tr", cell("th", "Buy"), cell("th", "Cost"), cell("th", "From"), cell("td")));
  const row = (item, from, itemCost, items = [], ask = "") => {
    const name = cell("th", `${item.count.toLocaleString()} `, icon("item", item.id, ""), " ", item.name);
    return cell("tr", name, cell("td", cost(itemCost, currencyNames, items)), cell("td", from), cell("td", ask));
  };
  shop.createTBody().append(
    ...vendors.map((item) => row(item, item.vendor, item.cost, item.items, wikiLink(item.vendor))),
    ...tradingPost.map((item) => row(item, "Trading Post", { 1: item.price * item.count })),
  );
  return withContent(element("div", "table"), shop);
}

// Vendor names are wiki page titles, such as Dungeon Armor and Weapons/Crucible of Eternity.
function wikiLink(title) {
  const link = element("a", "ask", "Wiki");
  link.href = `https://wiki.guildwars2.com/wiki/${encodeURIComponent(title.replaceAll(" ", "_")).replaceAll("%2F", "/")}`;
  link.target = "_blank";
  link.rel = "noopener";
  link.title = `${title} on the wiki`;
  return link;
}

function askButton(title, question) {
  const button = element("button", "ask", "Ask");
  button.type = "button";
  button.title = title;
  button.addEventListener("click", () => askAbout(question));
  return button;
}

function cell(tag, ...content) {
  return withContent(element(tag), ...content);
}

function element(tag, className = "", text = "") {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function withContent(el, ...content) {
  el.append(...content);
  return el;
}

function icon(kind, id, alt) {
  const img = element("img", "icon");
  img.src = `/icons/${kind}/${id}.png`;
  img.alt = alt;
  img.loading = "lazy";
  img.addEventListener("error", () => img.remove());
  return img;
}

// An amount of copper as coins, such as 12g 48s 30c.
function gold(copper) {
  const units = [["g", Math.floor(copper / 10000)], ["s", Math.floor(copper / 100) % 100], ["c", copper % 100]]
    .filter(([, value]) => value);
  return coinsElement((units.length ? units : [["c", 0]]).map(([unit, value]) => [unit, String(value)]));
}

// An amount of a wallet currency with its icon after it, colored as in the game.
function amount(count, id, name) {
  const span = element("span", "with-icon");
  span.dataset.currency = id;
  span.append(`${count.toLocaleString()} `, icon("currency", id, name ?? ""));
  return span;
}

// A step's cost by currency id: coins first, then other currencies, then the items a vendor wants, if any.
function cost(byCurrency, names, items = []) {
  const span = element("span", "cost");
  const add = (part) => span.append(span.childNodes.length ? " " : "", part);
  for (const [id, count] of Object.entries(byCurrency)) add(id === "1" ? gold(count) : amount(count, id, names[id]));
  for (const item of items) {
    const part = withContent(element("span", "with-icon"), `${item.count.toLocaleString()} `,
      icon("item", item.id, item.name));
    part.title = item.name;
    add(part);
  }
  return span;
}
