// The canvas at the top of the page. It does what the five scripts in steps/
// do, to the same figures; scripts/build_site.py puts both into the page.
(() => {
  "use strict";
  const $ = (q, from = document) => from.querySelector(q);
  const all = (q, from = document) => [...from.querySelectorAll(q)];
  const figures = JSON.parse($("#figures").textContent);
  const canvas = $("#canvas"), wires = $(".wires"), chart = $("#chart"), status = $("#status");
  const node = name => $(`[data-step=${name}]`, canvas);
  const still = matchMedia("(prefers-reduced-motion: reduce)"), narrow = matchMedia("(max-width: 860px)");
  const WIRES = [["orders", "shops"], ["shops", "total"], ["shops", "month"], ["month", "chart"]];
  const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  const SVG = "http://www.w3.org/2000/svg";
  const make = (tag, attributes, text) => {
    const made = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
    if (text !== undefined) made.textContent = text;
    return made;
  };

  // ---- wires, drawn between wherever the steps stand
  function end(name, side) {
    const step = node(name), small = step.classList.contains("small");
    const box = (small && side !== "top" && side !== "bottom" ? $(".icon", step) : step).getBoundingClientRect();
    const from = canvas.getBoundingClientRect();
    const middle = (box.left + box.right) / 2 - from.left;
    if (side === "top") return [middle, box.top - from.top - 2];
    if (side === "bottom") return [middle, box.bottom - from.top + 2];
    return [(side === "left" ? box.left : box.right) - from.left, (small || name === "shops" ? (box.top + box.bottom) / 2 : box.top + 17) - from.top];
  }
  function drawWires() {
    wires.replaceChildren();
    for (const [a, b] of WIRES) {
      const down = narrow.matches && a !== "orders";
      const [x1, y1] = end(a, down ? "bottom" : "right"), [x2, y2] = end(b, down ? "top" : "left");
      const bend = down ? Math.max(14, (y2 - y1) / 2) : Math.max(24, (x2 - x1) / 2);
      const d = down ? `M${x1} ${y1}C${x1} ${y1 + bend} ${x2} ${y2 - bend} ${x2} ${y2}`
                     : `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
      wires.append(make("path", { d }), make("path", { d, class: "pulse", "data-to": b }),
        make("circle", { cx: x1, cy: y1, r: 5.5 }), make("circle", { cx: x2, cy: y2, r: 5.5 }));
    }
  }

  // ---- what the steps make
  const ticked = () => all("input", node("shops")).filter(box => box.checked).map(box => box.value);
  const money = n => "£" + n.toLocaleString("en-GB");
  const sum = shop => figures[shop].revenue.reduce((a, b) => a + b, 0);
  const total = shops => shops.reduce((a, shop) => a + sum(shop), 0);
  function drawChart(shops) {
    const left = narrow.matches ? 86 : 62, right = 548, top = 10, bottom = 190;
    const x = i => left + i * (right - left) / 11, y = v => bottom - v * (bottom - top) / 10000;
    chart.replaceChildren();
    for (const v of [0, 5000, 10000])
      chart.append(make("line", { x1: left, x2: right, y1: y(v), y2: y(v), class: "grid" }),
        make("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end", class: "axis" }, money(v)));
    for (const i of [0, 3, 6, 9, 11])
      chart.append(make("text", { x: x(i), y: bottom + 24, "text-anchor": i === 11 ? "end" : i ? "middle" : "start", class: "axis" }, MONTHS[i]));
    for (const shop of shops) {
      const { revenue, colour } = figures[shop];
      chart.append(make("path", { d: "M" + revenue.map((v, i) => `${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("L"), stroke: colour, class: "line" }));
    }
    for (const shop of shops) {          // named in July, where the lines are furthest apart
      const { revenue, colour } = figures[shop];
      chart.append(make("text", { x: x(6), y: y(revenue[6]) + (shop === "Old Town" ? -9 : 20), "text-anchor": "middle", fill: colour, class: "tag" }, shop));
    }
    if (!shops.length) chart.append(make("text", { x: (left + right) / 2, y: (top + bottom) / 2, "text-anchor": "middle", class: "axis" }, "Tick a shop to draw its line"));
    chart.setAttribute("aria-label", shops.length ? `Revenue by month in 2026: ${shops.map(shop => `${shop} ${money(sum(shop))}`).join(", ")} for the year` : "No shop is ticked, so there is nothing to draw");
  }

  // ---- a run: a step starts when the ones before it have finished
  let run = 0;
  const wait = ms => new Promise(done => setTimeout(done, still.matches ? 0 : ms));
  function pulse(name) {
    const wire = $(`.pulse[data-to=${name}]`, wires);
    if (!wire || still.matches || !wire.animate) return;
    const length = wire.getTotalLength(), dash = Math.min(46, length / 2);
    wire.style.strokeDasharray = `${dash} ${length + dash}`;
    wire.animate([{ strokeDashoffset: dash, opacity: 1 }, { strokeDashoffset: -length, opacity: 1 }], { duration: 300, easing: "ease-in-out" });
  }
  async function start(names, shops, before) {
    const mine = ++run, later = names.map(node);
    later.forEach(step => step.classList.add("waiting"));
    const finish = name => {
      if (name === "total") $("#total").textContent = money(total(shops));
      if (name === "chart") drawChart(shops);
      node(name).classList.remove("waiting");
    };
    for (const group of [["orders"], ["shops"], ["total", "month"], ["chart"]]) {
      const now = group.filter(name => names.includes(name));
      if (!now.length) continue;
      if (group[0] !== names[0]) now.forEach(pulse);
      await wait(320);
      if (mine !== run) return;
      now.forEach(finish);
    }
    if (before) status.textContent = before;
  }

  // ---- what the reader does
  function choose(name) {
    all(".node", canvas).forEach(step => {
      const on = step.dataset.step === name;
      step.classList.toggle("chosen", on);
      $("button", step).setAttribute("aria-pressed", on);
    });
    all("pre", $("#code")).forEach(pre => pre.classList.toggle("shown", pre.dataset.step === name));
  }
  all(".node > button", canvas).forEach(button => button.addEventListener("click", () => {
    const step = button.parentElement.dataset.step;
    choose(step);
    status.textContent = `This is the Python in “${$(".title", button).textContent}”.`;
  }));
  all("input", node("shops")).forEach(box => box.addEventListener("change", () =>
    start(["shops", "total", "month", "chart"], ticked(), "Four steps ran again. Orders didn’t, because nothing before it changed.")));
  $("#copy").addEventListener("click", async () => {
    const button = $("#copy");
    try { await navigator.clipboard.writeText($("#install").textContent); button.textContent = "Copied"; }
    catch { getSelection().selectAllChildren($("#install")); button.textContent = "Press Ctrl+C"; }
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  });

  drawChart(ticked());
  $("#total").textContent = money(total(ticked()));
  choose("month");
  drawWires();
  narrow.addEventListener("change", () => drawChart(ticked()));
  new ResizeObserver(drawWires).observe(canvas);
  if (document.fonts) document.fonts.ready.then(drawWires);
  start(["orders", "shops", "total", "month", "chart"], ticked());
})();
