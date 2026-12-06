// The legendary plan widget, drawn from the data of the plan_legendary tool: a header like an achievement with the
// costs, and the plan as a quest log. Each made part is a quest with its objectives in order: items to buy or get, parts
// made by other quests, then making it. The first quest that can be started is the next step. A toggle switches
// between the fastest plan (instant buy, buy tradable parts) and the cheapest (buy orders, craft when cheaper).
// Coins come from answer.js, askAbout from app.js.

function planWidget(plan) {
  const { tree } = plan.fast;
  const currencyNames = Object.fromEntries([...plan.fast.totals, ...plan.cheap.totals].map((c) => [c.id, c.name]));
  const section = element("section", "plan");
  section.setAttribute("aria-label", `Plan for ${tree.name}`);

  const headSlot = element("div");
  const prices = element("div", "plan-prices");
  prices.setAttribute("role", "group");
  prices.setAttribute("aria-label", "Plan");
  let headTile = element("div");
  const head = withContent(element("div", "plan-head"), headTile, headSlot, prices);
  const costSlot = element("div");
  const logSlot = element("div");
  const priceButtons = [["Fastest", "fast"], ["Cheapest", "cheap"]].map(([label, mode]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.title =
      mode === "fast"
        ? "Buy tradable parts instantly from the lowest sell listing"
        : "Place buy orders at the highest current one, and craft parts when that is cheaper";
    button.addEventListener("click", () => {
      priceButtons.forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
      const view = plan[mode];
      const done = view.quests.filter((q) => q.done).length;
      const next = tile(tree.id, done, view.quests.length, done === view.quests.length ? "done" : "");
      headTile.replaceWith(next);
      headTile = next;
      const total = Object.fromEntries(view.totals.map((c) => [c.id, c.need]));
      costSlot.replaceChildren(withContent(element("div", "tags"), ...costTags(total, currencyNames)));
      logSlot.replaceChildren(...questLog(view, tree.name, currencyNames));
    });
    return button;
  });
  prices.append(...priceButtons);
  headSlot.append(element("div", "eyebrow", "Obtaining"), withContent(element("h3"), tree.name), costSlot);
  section.append(head);
  if (plan.in_legendary_armory) section.append(element("p", "note", "It is already in your legendary armory."));
  section.append(logSlot);
  priceButtons[0].click();
  for (const note of plan.notes ?? []) section.append(element("p", "note", note));
  return section;
}

// A cost as one tag per currency, so the amounts are easy to tell apart.
function costTags(byCurrency, currencyNames) {
  return Object.entries(byCurrency).map(([id, count]) => cost({ [id]: count }, currencyNames));
}

// Everything to buy, the next step, then the other quests that can be started, the locked ones and the done ones.
// Quests are in recipe order with parts first, the order the owned items are counted in.
function questLog(view, goal, currencyNames) {
  const open = view.quests.filter((q) => !q.done);
  const available = open.filter((q) => !q.needs.length);
  const locked = open.filter((q) => q.needs.length);
  const done = view.quests.filter((q) => q.done);
  const quest = (q, expanded = false) => questItem(q, goal, currencyNames, expanded);
  const log = [];
  if (open.length) {
    const total = cost(Object.fromEntries(view.totals.map((c) => [c.id, c.need])), currencyNames);
    log.push(group("Materials to buy", [shoppingList(view.shopping, currencyNames)], false, total, false));
  }
  if (available.length) {
    log.push(withContent(element("div", "next"), element("div", "eyebrow", "Next step"), quest(available[0], true)));
  }
  if (available.length > 1) log.push(group("Available", available.slice(1).map((q) => quest(q)), true));
  if (locked.length) log.push(group("Not yet available", locked.map((q) => quest(q)), true));
  if (done.length) log.push(group("Completed", done.map((q) => quest(q)), false));
  return log;
}

// A group under a header that folds it, with the number of quests in it.
function group(label, content, open, extra, counted = true) {
  const header = element("button");
  header.type = "button";
  header.append(counted ? `${label} (${content.length})` : label);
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
  // The title shows and hides the objectives. Done quests have none, so theirs is plain text.
  const title = element(objectives.length ? "button" : "div", "title", questTitle(q));
  const list = withContent(element("ol"), ...objectives);
  if (objectives.length) {
    title.type = "button";
    const set = (show) => {
      list.hidden = !show;
      title.setAttribute("aria-expanded", String(show));
    };
    set(expanded);
    title.addEventListener("click", () => set(list.hidden));
  }
  const tags = element("div", "tags");
  if (q.how) tags.append(element("span", "", q.how));
  tags.append(...costTags(q.cost, currencyNames));
  const summary = withContent(element("div", "summary"), title, q.done ? element("div", "completed", "Completed") : tags);
  if (locked) summary.append(element("p", "needs", `Needs ${q.needs.join(", ")} first`));
  // Ask sits beside the summary only, so the objectives use the full width.
  const head = withContent(element("div", "head"), summary);
  if (!status) {
    const count = q.need - q.have;
    const verb = q.make === "obtain" ? "get" : "make";
    const question = q.make === "achievement"
      ? `How do I complete ${q.source} for ${goal}?`
      : `How do I ${verb} ${count} ${q.name} for ${goal}?`;
    head.append(askButton("Ask how to do this quest", question));
  }
  body.append(head, list);
  const box = tile(q.id, finished, q.objectives.length, status);
  item.append(box, body);
  if (q.done) washFromIcon(box.querySelector("img"), item);
  return item;
}

function questTitle(q) {
  const count = q.done ? q.need : q.need - q.have;
  const name = count > 1 ? `${count.toLocaleString()} ${q.name}` : q.name;
  const titles = { exchange: `Exchange for ${name}`, obtain: `Obtain ${name}`, achievement: `Complete ${q.source}` };
  return titles[q.make] ?? `Craft ${name}`;
}

// An objective: a checkbox, what to do and where, and its cost. Parts that another quest makes wait on it,
// and making the item waits on all the others.
function objective(o, q, currencyNames) {
  const missing = (o.need ?? 0) - (o.have ?? 0);
  const done = o.kind !== "make" && missing <= 0;
  const waiting = o.kind === "make" ? q.objectives.some((x) => x.have < x.need) : o.kind === "part" && !done;
  const li = element("li", done ? "done" : waiting ? "waiting" : "");
  const text = element("span");
  const where = (value) => text.append(" ", element("span", "where", value));
  const amount = `${missing.toLocaleString()} ${o.name}`;
  if (o.kind === "buy") {
    text.append(`Buy ${amount}`);
    where("Trading Post");
  } else if (o.kind === "vendor") {
    text.append(`Buy ${amount} `, wikiLink(o.where));
  } else if (o.kind === "get") {
    text.append(`Get ${amount}`);
    if (o.where) where(o.where);
  } else if (o.kind === "unlock") {
    text.append(`Unlock ${o.name}`);
  } else if (o.kind === "text") {
    text.append(o.name);
  } else if (o.kind === "progress") {
    text.append(o.name);
    where(`${o.have.toLocaleString()}/${o.need.toLocaleString()}`);
  } else if (o.kind === "part") {
    text.append(o.name);
    if (waiting) where("from its quest");
  } else {
    if (q.make === "forge") text.append("Combine them in the Mystic Forge");
    else if (q.make === "exchange") text.append("Exchange them ", wikiLink(q.source));
    else text.append(`Craft it as ${q.source}`);
  }
  const price = element("span", "price");
  if (o.cost && !done) price.append(cost(o.cost, currencyNames));
  li.append(element("span", "box", done ? "✓" : ""), text, price);
  return li;
}

// The item's icon filled from the bottom by the share done, with the count over it until done, as achievements in
// the game have. The icon is dimmed until done and grey while locked.
function tile(id, done, all, status) {
  const box = element("div", `tile ${status}`);
  const share = all ? Math.round((done / all) * 100) : 0;
  const fill = element("div", share ? "fill" : "fill empty");
  fill.style.height = `${share}%`;
  box.append(icon("item", id, ""), fill);
  if (status !== "done") box.append(element("span", "num", `${done}/${all}`));
  return box;
}

// Sets --wash, the color of a done quest, to the icon's main color, as completed achievements in the game have. Pixels
// count by how colorful they are, so grey and dark edges don't make it muddy, and the color is brightened.
function washFromIcon(img, quest) {
  img?.addEventListener("load", () => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 16;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    context.drawImage(img, 0, 0, 16, 16);
    const data = context.getImageData(0, 0, 16, 16).data;
    const sum = [0, 0, 0];
    let weights = 0;
    for (let i = 0; i < data.length; i += 4) {
      const [r, g, b, a] = data.slice(i, i + 4);
      const weight = ((Math.max(r, g, b) - Math.min(r, g, b)) / 255) ** 2 * (a / 255);
      [r, g, b].forEach((v, c) => (sum[c] += v * weight));
      weights += weight;
    }
    if (weights < 1) return;
    const color = sum.map((v) => v / weights);
    const scale = 220 / Math.max(...color);
    quest.style.setProperty("--wash", `rgb(${color.map((v) => Math.round(Math.min(255, v * scale))).join(" ")})`);
  });
}

// Every item to buy once, with its count over all steps. Vendors come first, so each is visited once, and the
// Trading Post last, since its prices change. Items by name within each. Vendor names link to the vendor's wiki page,
// which shows where the vendor is on a map.
function shoppingList(shopping, currencyNames) {
  const byName = (a, b) => a.name.localeCompare(b.name);
  const tradingPost = [...shopping.trading_post].sort(byName);
  const vendors = [...shopping.vendors].sort((a, b) => a.vendor.localeCompare(b.vendor) || byName(a, b));
  if (!tradingPost.length && !vendors.length) return element("p", "note", "Nothing left to buy.");
  const shop = element("table", "plan-totals plan-shopping");
  shop.createTHead().append(cell("tr", cell("th", "Buy"), cell("th", "From"), cell("th", "Cost")));
  const row = (item, from, itemCost, items = []) => {
    const name = cell("th", `${item.count.toLocaleString()} `, icon("item", item.id, ""), " ", item.name);
    return cell("tr", name, cell("td", from), cell("td", cost(itemCost, currencyNames, items)));
  };
  shop.createTBody().append(
    ...vendors.map((item) => row(item, wikiLink(item.vendor), item.cost, item.items)),
    ...tradingPost.map((item) => row(item, "Trading Post", { 1: item.price * item.count })),
  );
  return withContent(element("div", "table"), shop);
}

// A vendor's name, linked to its wiki page. Vendor names are wiki page titles, such as Dungeon Armor and
// Weapons/Crucible of Eternity.
function wikiLink(title) {
  const link = element("a", "vendor", title);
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
