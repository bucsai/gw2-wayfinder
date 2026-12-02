// The legendary plan widget, drawn from the data of the plan_legendary tool: totals, progress and the steps as a
// tree. Each open step has a button that asks Wayfinder how to do it. Coins come from answer.js, ask from app.js.

function planWidget(plan) {
  const { tree, totals } = plan;
  const currencyNames = Object.fromEntries(totals.map((c) => [c.id, c.name]));
  const section = element("section", "plan");
  section.setAttribute("aria-label", `Plan for ${tree.name}`);

  const title = element("h3");
  title.append(icon("item", tree.id, ""), " ", tree.name);
  section.append(title);
  if (plan.in_legendary_armory) section.append(element("p", "note", "It is already in your legendary armory."));

  // What the plan costs. With the wallet, also what the player has and what is still missing.
  const table = element("table", "plan-totals");
  const known = totals.some((c) => c.have !== undefined);
  const value = (c, count) => (c.id === 1 ? gold(count) : amount(count, c.id, c.name));
  const cell = (tag, ...content) => withContent(element(tag), ...content);
  const have = (c) => Object.assign(c, { className: "have" });
  if (known) table.createTHead().append(cell("tr", cell("td"), have(cell("th", "Have")), cell("th", "Need"), cell("th", "Missing")));
  const body = table.createTBody();
  for (const c of totals) {
    const row = cell("tr", cell("th", c.name));
    if (known) row.append(have(cell("td", value(c, c.have))));
    row.append(cell("td", value(c, c.need)));
    if (known) {
      const missing = c.missing ? cell("td", "−", value(c, c.missing)) : cell("td", "✓");
      missing.className = c.missing ? "short" : "enough";
      row.append(missing);
    }
    body.append(row);
  }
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

  const toggles = [];
  const controls = element("div", "plan-controls");
  for (const [label, open] of [["Expand all", true], ["Collapse all", false]]) {
    const button = element("button", "link", label);
    button.type = "button";
    button.addEventListener("click", () => toggles.forEach((set) => set(open)));
    controls.append(button);
  }
  section.append(controls);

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
    if (Object.keys(node.cost).length) details.append(cost(node.cost, currencyNames));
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
  section.append(withContent(element("ul", "plan-tree"), step(tree)));

  for (const note of plan.notes ?? []) section.append(element("p", "note", note));
  return section;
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
