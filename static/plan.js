// The legendary plan widget, drawn from the data of the plan_legendary tool: totals, progress, and in two tabs the
// steps as a tree and a shopping list. A toggle switches between the plans at instant-buy and buy-order prices,
// which can differ in what is crafted and what is bought. Each open step has a button that asks Wayfinder how to do
// it, and each vendor row one that asks where to find the vendor. Coins and waypoints come from answer.js, ask from
// app.js.

function planWidget(plan) {
  const { tree } = plan.instant;
  const currencyNames = Object.fromEntries([...plan.instant.totals, ...plan.order.totals].map((c) => [c.id, c.name]));
  const section = element("section", "plan");
  section.setAttribute("aria-label", `Plan for ${tree.name}`);

  const title = element("h3");
  title.append(icon("item", tree.id, ""), " ", tree.name);
  section.append(title);
  if (plan.in_legendary_armory) section.append(element("p", "note", "It is already in your legendary armory."));

  // Tabs on the left, the price toggle on the right. Only one tab shows at a time, to keep the widget small.
  const totalsSlot = element("div", "table");
  const progressSlot = element("div", "plan-progress");
  const stepsPanel = element("div", "plan-panel");
  const listPanel = element("div", "plan-panel");
  const tabs = element("div", "plan-tabs");
  tabs.setAttribute("role", "tablist");
  const tabButtons = [["Steps", stepsPanel], ["Shopping list", listPanel]].map(([label, panel]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.setAttribute("role", "tab");
    button.addEventListener("click", () => {
      for (const [other, otherPanel] of tabButtons) {
        other.setAttribute("aria-selected", String(other === button));
        otherPanel.hidden = other !== button;
      }
    });
    return [button, panel];
  });
  tabs.append(...tabButtons.map(([button]) => button));
  tabButtons[0][0].click();

  const prices = element("div", "plan-prices");
  prices.setAttribute("role", "group");
  prices.setAttribute("aria-label", "Trading Post prices");
  const priceButtons = [["Instant buy", "instant"], ["Buy orders", "order"]].map(([label, mode]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.title = mode === "instant" ? "Buy from the lowest sell listing" : "Place buy orders at the highest current one";
    button.addEventListener("click", () => {
      priceButtons.forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
      const view = plan[mode];
      totalsSlot.replaceChildren(totalsTable(view.totals));
      progressSlot.replaceChildren(...progressBar(view.tree));
      stepsPanel.replaceChildren(...stepTree(view.tree, currencyNames));
      listPanel.replaceChildren(shoppingList(view.shopping, currencyNames));
    });
    return button;
  });
  prices.append(...priceButtons);
  section.append(totalsSlot, progressSlot, withContent(element("div", "plan-bar"), tabs, prices), stepsPanel, listPanel);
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

// The bar counts every step, so it moves often. The label also counts the parts the item is made from, which are
// the rows shown at first.
function progressBar(tree) {
  const steps = flatten(tree);
  const done = steps.filter((step) => step.done).length;
  const parts = tree.parts.length ? tree.parts : [tree];
  const partsDone = parts.filter((part) => part.done).length;
  const progress = document.createElement("progress");
  progress.max = steps.length;
  progress.value = done;
  progress.setAttribute("aria-label", "Steps done");
  return [progress, `${partsDone} of ${parts.length} parts · ${done} of ${steps.length} steps done`];
}

// The expand and collapse buttons and the tree. Only the first level is open at first, so the next steps show
// without scrolling.
function stepTree(tree, currencyNames) {
  const toggles = [];
  const controls = element("div", "plan-controls");
  for (const [label, open] of [["Expand all", true], ["Collapse all", false]]) {
    const button = element("button", "link", label);
    button.type = "button";
    button.addEventListener("click", () => toggles.forEach((set) => set(open)));
    controls.append(button);
  }

  const step = (node, depth = 0) => {
    const li = document.createElement("li");
    const line = element("div", node.done ? "step done" : "step");
    li.append(line);
    if (node.parts.length) {
      const list = element("ul");
      list.append(...node.parts.map((part) => step(part, depth + 1)));
      const toggle = element("button", "toggle");
      toggle.type = "button";
      toggle.setAttribute("aria-label", `Show or hide the parts of ${node.name}`);
      const set = (open) => {
        list.hidden = !open;
        toggle.setAttribute("aria-expanded", String(open));
      };
      set(depth === 0);
      toggle.addEventListener("click", () => set(list.hidden));
      toggles.push(set);
      line.append(toggle);
      li.append(list);
    } else {
      line.append(element("span", "toggle"));
    }
    const mark = element("span", "mark", node.done ? "✓" : "");
    mark.title = node.done ? "Done" : "To do";
    // The icon and name on the first line, have/need, how and cost as tags below them.
    const name = element("span", "name");
    const label = element("span", "with-icon");
    label.append(icon("item", node.id, ""), " ", node.name);
    const details = element("span", "details");
    details.append(element("span", "count", `${node.have}/${node.need}`));
    if (node.how && !node.done) details.append(element("span", "how", node.how));
    if (Object.keys(node.cost).length) details.append(cost(node.cost, currencyNames));
    name.append(label, details);
    line.append(mark, name);
    if (!node.done) {
      const verb = node.parts.length ? "make" : "get";
      const question = `How do I ${verb} ${node.need - node.have} ${node.name} for ${tree.name}?`;
      line.append(askButton("Ask how to do this step", question));
    }
    return li;
  };
  return [controls, withContent(element("ul", "plan-tree"), step(tree))];
}

// Every item to buy once, with its count over all steps. Vendors come first, so each is visited once, and the
// Trading Post last, since its prices change. Items by name within each. The totals above give the sum. Vendor rows
// show the nearest waypoint and have a button that asks where to find the vendor.
function shoppingList(shopping, currencyNames) {
  const byName = (a, b) => a.name.localeCompare(b.name);
  const tradingPost = [...shopping.trading_post].sort(byName);
  const vendors = [...shopping.vendors].sort((a, b) => a.vendor.localeCompare(b.vendor) || byName(a, b));
  if (!tradingPost.length && !vendors.length) return element("p", "note", "Nothing left to buy.");
  const shop = element("table", "plan-totals plan-shopping");
  shop.createTHead().append(cell("tr", cell("th", "Buy"), cell("th", "From"), cell("th", "Cost"), cell("td")));
  const row = (item, from, itemCost, items = [], ask = "") => {
    const name = cell("th", `${item.count.toLocaleString()} `, icon("item", item.id, ""), " ", item.name, " ",
      element("span", "count", `${item.have}/${item.need}`));
    return cell("tr", name, cell("td", from), cell("td", cost(itemCost, currencyNames, items)), cell("td", ask));
  };
  shop.createTBody().append(
    ...vendors.map((item) => row(item, vendorCell(item), item.cost, item.items, askButton(
      "Ask where to find this vendor", `Where do I buy ${item.count} ${item.name} from ${item.vendor}?`))),
    ...tradingPost.map((item) => row(item, "Trading Post", { 1: item.price * item.count })),
  );
  return withContent(element("div", "table"), shop);
}

// The vendor's name, its location as a tooltip, and under them the nearest waypoint, which copies on click.
function vendorCell(item) {
  const name = element("span", "", item.vendor);
  if (item.location) name.title = item.location;
  return item.waypoint ? withContent(element("span", "vendor"), name, waypointButton(item.waypoint.name,
    item.waypoint.chat_link)) : name;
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

function flatten(node) {
  return [node, ...node.parts.flatMap(flatten)];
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
