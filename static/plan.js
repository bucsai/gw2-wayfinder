// The legendary plan widget, drawn from the data of the plan_legendary tool: totals, progress, and in two tabs the
// steps as a tree and a shopping list. Trading Post costs follow a toggle between instant-buy and buy-order prices.
// Each open step has a button that asks Wayfinder how to do it. Coins come from answer.js, ask from app.js.

function planWidget(plan) {
  const { tree, totals, shopping } = plan;
  const currencyNames = Object.fromEntries(totals.instant.map((c) => [c.id, c.name]));
  const section = element("section", "plan");
  section.setAttribute("aria-label", `Plan for ${tree.name}`);
  let mode = "instant";
  const repaints = []; // redraw what depends on the price mode

  const title = element("h3");
  title.append(icon("item", tree.id, ""), " ", tree.name);
  section.append(title);
  if (plan.in_legendary_armory) section.append(element("p", "note", "It is already in your legendary armory."));

  // What the plan costs. With the wallet, also what the player has and what is still missing.
  const table = element("table", "plan-totals");
  const known = totals.instant.some((c) => c.have !== undefined);
  const value = (c, count) => (c.id === 1 ? gold(count) : amount(count, c.id, c.name));
  const have = (c) => Object.assign(c, { className: "have" });
  if (known) table.createTHead().append(cell("tr", cell("td"), have(cell("th", "Have")), cell("th", "Need"), cell("th", "Missing")));
  const body = table.createTBody();
  repaints.push(() => body.replaceChildren(...totals[mode].map((c) => {
    const row = cell("tr", cell("th", c.name));
    if (known) row.append(have(cell("td", value(c, c.have))));
    row.append(cell("td", value(c, c.need)));
    if (known) {
      const missing = c.missing ? cell("td", "−", value(c, c.missing)) : cell("td", "✓");
      missing.className = c.missing ? "short" : "enough";
      row.append(missing);
    }
    return row;
  })));
  section.append(withContent(element("div", "table"), table));

  // The bar counts every step, so it moves often. The label also counts the parts the item is made from, which are
  // the rows shown at first.
  const steps = flatten(tree);
  const done = steps.filter((step) => step.done).length;
  const parts = tree.parts.length ? tree.parts : [tree];
  const partsDone = parts.filter((part) => part.done).length;
  const progress = document.createElement("progress");
  progress.max = steps.length;
  progress.value = done;
  progress.setAttribute("aria-label", "Steps done");
  section.append(withContent(element("div", "plan-progress"), progress,
    `${partsDone} of ${parts.length} parts · ${done} of ${steps.length} steps done`));

  // Tabs on the left, the price toggle on the right. Only one tab shows at a time, to keep the widget small.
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
  const priceButtons = [["Instant buy", "instant"], ["Buy orders", "order"]].map(([label, value]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.title = value === "instant" ? "Buy from the lowest sell listing" : "Place buy orders at the highest current one";
    button.addEventListener("click", () => {
      mode = value;
      priceButtons.forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
      repaints.forEach((repaint) => repaint());
    });
    return button;
  });
  prices.append(...priceButtons);
  section.append(withContent(element("div", "plan-bar"), tabs, prices));
  section.append(stepsPanel, listPanel);

  const toggles = [];
  const controls = element("div", "plan-controls");
  for (const [label, open] of [["Expand all", true], ["Collapse all", false]]) {
    const button = element("button", "link", label);
    button.type = "button";
    button.addEventListener("click", () => toggles.forEach((set) => set(open)));
    controls.append(button);
  }
  stepsPanel.append(controls);

  // Only the first level is open at first, so the next steps show without scrolling.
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
    const costSlot = element("span", "slot");
    details.append(costSlot);
    repaints.push(() => costSlot.replaceChildren(...(Object.keys(node.cost[mode]).length ? [cost(node.cost[mode], currencyNames)] : [])));
    name.append(label, details);
    line.append(mark, name);
    if (!node.done) {
      const ask = element("button", "ask", "Ask");
      ask.type = "button";
      ask.title = `Ask how to do this step`;
      const verb = node.parts.length ? "make" : "get";
      ask.addEventListener("click", () => askAbout(`How do I ${verb} ${node.need - node.have} ${node.name} for ${tree.name}?`));
      line.append(ask);
    }
    return li;
  };
  stepsPanel.append(withContent(element("ul", "plan-tree"), step(tree)));

  // Every item to buy once, with its count over all steps, in a table each for the Trading Post and vendors. Only
  // tables with items show.
  const { trading_post: tradingPost, vendors } = shopping;
  const itemName = (item) => {
    const name = element("th", "with-icon");
    name.append(icon("item", item.id, ""), " ", item.name, " ", element("span", "count", `${item.have}/${item.need}`));
    return name;
  };
  const shoppingTable = (heading, columns) => {
    const shop = element("table", "plan-totals plan-shopping");
    shop.createTHead().append(cell("tr", cell("td"), ...columns.map((column) => cell("th", column))));
    listPanel.append(element("h4", "", heading), withContent(element("div", "table"), shop));
    return [shop.createTBody(), shop.createTFoot()];
  };
  if (tradingPost.length) {
    const [rows, sum] = shoppingTable("Trading Post", ["Buy", "Each", "Total"]);
    repaints.push(() => {
      rows.replaceChildren(...tradingPost.map((item) => cell("tr", itemName(item), cell("td", item.count.toLocaleString()),
        cell("td", gold(item[mode])), cell("td", gold(item[mode] * item.count)))));
      const total = tradingPost.reduce((all, item) => all + item[mode] * item.count, 0);
      sum.replaceChildren(cell("tr", cell("th", "Total"), cell("td"), cell("td"), cell("td", gold(total))));
    });
  }
  if (vendors.length) {
    const [rows, sum] = shoppingTable("Vendors", ["Buy", "Vendor", "Cost"]);
    rows.append(...vendors.map((item) => cell("tr", itemName(item), cell("td", item.count.toLocaleString()),
      cell("td", item.vendor), cell("td", cost(item.cost, currencyNames)))));
    const total = {};
    for (const item of vendors) {
      for (const [id, count] of Object.entries(item.cost)) total[id] = (total[id] ?? 0) + count;
    }
    sum.append(cell("tr", cell("th", "Total"), cell("td"), cell("td"), cell("td", cost(total, currencyNames))));
  }
  if (!tradingPost.length && !vendors.length) listPanel.append(element("p", "note", "Nothing left to buy."));

  priceButtons[0].click();
  for (const note of plan.notes ?? []) section.append(element("p", "note", note));
  return section;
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

// A step's cost by currency id: coins first, then other currencies.
function cost(byCurrency, names) {
  const span = element("span", "cost");
  for (const [id, count] of Object.entries(byCurrency)) {
    if (span.childNodes.length) span.append(" ");
    span.append(id === "1" ? gold(count) : amount(count, id, names[id]));
  }
  return span;
}
