"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="control-token"]').content;
  const SVGNS = "http://www.w3.org/2000/svg";
  const state = { hours: 168, summary: null, expanded: {} };

  // ---------- formatting ----------
  const usd = (v, sign = false) => {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    const s = Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const prefix = v < 0 ? "−$" : sign && v > 0 ? "+$" : "$";
    return prefix + s;
  };
  const pct = (v, d = 1) => (v === null || v === undefined ? "—" : (v * 100).toFixed(d) + "%");
  const cents = (v) => (v === null || v === undefined ? "—" : (v * 100).toFixed(1) + "¢");
  const num = (v, d = 2) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));
  const ago = (ts) => {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 90) return Math.round(s) + "s ago";
    if (s < 5400) return Math.round(s / 60) + "m ago";
    return Math.round(s / 3600) + "h ago";
  };
  const when = (ts) => new Date(ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const kindName = (k) => (k === "high" ? "High" : k === "low" ? "Low" : k || "");

  // ---------- DOM helpers (all data goes through textContent) ----------
  function el(tag, attrs = {}, text) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null) continue;
      if (k === "class") e.className = v;
      else e.setAttribute(k, v);
    }
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function svg(tag, attrs = {}, text) {
    const e = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text !== undefined) e.textContent = String(text);
    return e;
  }
  const $ = (id) => document.getElementById(id);
  function setText(id, text, cls) {
    const n = $(id);
    n.textContent = text;
    if (cls !== undefined) n.className = n.className.split(" ").filter((c) => !["pos", "neg", "up", "down"].includes(c)).concat(cls ? [cls] : []).join(" ");
  }
  const signCls = (v) => (v > 1e-9 ? "pos" : v < -1e-9 ? "neg" : "");

  function pill(kind, label) {
    const p = el("span", { class: "pill " + kind });
    const icon = kind === "win" ? "✓" : kind === "loss" ? "✗" : kind === "locked" ? "●" : "·";
    p.appendChild(el("span", { class: "i", "aria-hidden": "true" }, icon));
    p.appendChild(document.createTextNode(label));
    return p;
  }

  // On narrow screens CSS turns rows into cards: each cell shows its column label (data-label),
  // the `title` column becomes the card heading and `minor` columns are hidden.
  function table(id, columns, rows, emptyText, opts = {}) {
    const t = $(id);
    t.replaceChildren();
    t.classList.toggle("cards", opts.cards !== false);
    const thead = el("thead");
    const hr = el("tr");
    for (const c of columns) hr.appendChild(el("th", { class: c.num ? "num" : null }, c.label));
    thead.appendChild(hr);
    const tbody = el("tbody");
    if (!rows.length) {
      const tr = el("tr", { class: "empty-row" });
      tr.appendChild(el("td", { colspan: String(columns.length) }, emptyText));
      tbody.appendChild(tr);
    }
    for (const r of rows) {
      const tr = el("tr");
      for (const c of columns) {
        const td = el("td", { class: [c.num ? "num" : "", c.wrap ? "wrap" : "", c.title ? "title" : "", c.minor ? "minor" : ""].join(" ").trim() || null });
        td.dataset.label = c.label;
        const v = c.value(r);
        if (v instanceof Node) td.appendChild(v);
        else td.textContent = v === null || v === undefined ? "—" : String(v);
        if (c.title && c.extra) td.appendChild(el("span", { class: "m-only" }, " · " + c.extra(r)));
        if (c.cls) {
          const k = c.cls(r);
          if (k) td.classList.add(k);
        }
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    t.appendChild(thead);
    t.appendChild(tbody);
    // phones: show the first few cards, with a button for the rest
    const wrap = t.parentElement;
    let more = wrap && wrap.nextElementSibling && wrap.nextElementSibling.classList.contains("more-btn") ? wrap.nextElementSibling : null;
    const long = opts.cards !== false && rows.length > MOBILE_ROWS;
    t.classList.toggle("collapsed", long && !state.expanded[id]);
    if (long && wrap) {
      if (!more) {
        more = el("button", { class: "btn more-btn", type: "button" });
        more.addEventListener("click", () => {
          state.expanded[id] = !state.expanded[id];
          t.classList.toggle("collapsed", !state.expanded[id]);
          more.textContent = state.expanded[id] ? "Show fewer" : `Show all (${more.dataset.n})`;
        });
        wrap.after(more);
      }
      more.dataset.n = String(rows.length);
      more.textContent = state.expanded[id] ? "Show fewer" : `Show all (${rows.length})`;
    } else if (more) {
      more.remove();
    }
  }
  const MOBILE_ROWS = 6;

  async function getJSON(path) {
    const r = await fetch(path, { cache: "no-store" });
    if (!r.ok) throw new Error(path + " " + r.status);
    return r.json();
  }

  // ---------- tooltip ----------
  function tooltip(container) {
    let tip = container.querySelector(".tooltip");
    if (!tip) {
      tip = el("div", { class: "tooltip", role: "status" });
      tip.hidden = true;
      container.appendChild(tip);
    }
    return {
      show(x, y, value, label, keyColor) {
        tip.replaceChildren();
        const v = el("div", { class: "v" });
        if (keyColor) {
          const key = el("span", { class: "key" });
          key.style.background = keyColor;
          v.appendChild(key);
        }
        v.appendChild(document.createTextNode(value));
        tip.appendChild(v);
        tip.appendChild(el("div", { class: "k" }, label));
        tip.hidden = false;
        const w = container.clientWidth;
        const tw = tip.offsetWidth;
        tip.style.left = Math.min(Math.max(0, x + 12), w - tw) + "px";
        tip.style.top = Math.max(0, y - 44) + "px";
      },
      hide() { tip.hidden = true; },
    };
  }

  function niceTicks(min, max, count = 5) {
    if (min === max) { min -= 1; max += 1; }
    const span = max - min;
    const step0 = span / count;
    const mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const norm = step0 / mag;
    const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
    const lo = Math.floor(min / step) * step;
    const hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v * 1e6) / 1e6);
    return { lo, hi, ticks };
  }
  const tickLabel = (v) => {
    const a = Math.abs(v);
    const s = a >= 10000 ? (a / 1000).toFixed(a % 1000 === 0 ? 0 : 1) + "K" : a.toLocaleString(undefined, { maximumFractionDigits: 2 });
    return (v < 0 ? "−$" : "$") + s;
  };
  const cssVar = (name) => getComputedStyle(document.querySelector(".viz-root")).getPropertyValue(name).trim();

  // ---------- equity chart ----------
  function renderEquity(points, startEquity) {
    const box = $("equity-chart");
    const tableBox = $("equity-table");
    box.replaceChildren();
    if (!points.length) {
      box.appendChild(el("div", { class: "empty" }, "No equity history yet. The bot records a snapshot every cycle."));
      tableBox.replaceChildren();
      return;
    }
    const narrow = box.clientWidth < 520;
    const W = Math.max(280, box.clientWidth), H = narrow ? 200 : 250;
    const m = narrow ? { l: 50, r: 64, t: 12, b: 24 } : { l: 64, r: 74, t: 14, b: 26 };
    const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
    let ymin = Math.min(...ys), ymax = Math.max(...ys);
    if (startEquity !== null && startEquity !== undefined) { ymin = Math.min(ymin, startEquity); ymax = Math.max(ymax, startEquity); }
    const pad = Math.max((ymax - ymin) * 0.08, 0.5);
    const yt = niceTicks(ymin - pad, ymax + pad, 4);
    const x0 = xs[0], x1 = xs.length > 1 ? xs[xs.length - 1] : xs[0] + 1;
    const X = (t) => m.l + ((t - x0) / (x1 - x0)) * (W - m.l - m.r);
    const Y = (v) => m.t + (1 - (v - yt.lo) / (yt.hi - yt.lo)) * (H - m.t - m.b);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, height: String(H), role: "img", "aria-label": "Equity over time" });
    for (const v of yt.ticks) {
      s.appendChild(svg("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }));
      s.appendChild(svg("text", { class: "tick", x: m.l - 8, y: Y(v) + 4, "text-anchor": "end" }, tickLabel(v)));
    }
    const spanH = (x1 - x0) / 3600;
    const fmt = (t) => new Date(t * 1000).toLocaleString(undefined, spanH <= 48 ? { hour: "2-digit", minute: "2-digit" } : { month: "short", day: "numeric" });
    const nX = Math.max(2, Math.min(6, Math.floor((W - m.l - m.r) / 110)));
    for (let i = 0; i < nX; i++) {
      const t = x0 + ((x1 - x0) * i) / (nX - 1);
      s.appendChild(svg("text", { class: "tick", x: X(t), y: H - 6, "text-anchor": i === 0 ? "start" : i === nX - 1 ? "end" : "middle" }, fmt(t)));
    }
    s.appendChild(svg("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }));
    const d = points.map((p, i) => (i ? "L" : "M") + X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join("");
    s.appendChild(svg("path", { class: "series-area", d: d + `L${X(xs[xs.length - 1]).toFixed(1)},${H - m.b}L${X(xs[0]).toFixed(1)},${H - m.b}Z` }));
    if (startEquity !== null && startEquity !== undefined) {
      s.appendChild(svg("line", { class: "refline", x1: m.l, x2: W - m.r, y1: Y(startEquity), y2: Y(startEquity) }));
      s.appendChild(svg("text", { class: "reflabel", x: W - m.r + 6, y: Y(startEquity) + 4 }, "Start " + usd(startEquity).replace(".00", "")));
    }
    s.appendChild(svg("path", { class: "series-line", d }));
    const last = points[points.length - 1];
    s.appendChild(svg("circle", { class: "end-dot", cx: X(last[0]), cy: Y(last[1]), r: 4 }));
    const endY = Math.abs(Y(last[1]) - Y(startEquity ?? -1e18)) < 14 ? Y(last[1]) - 10 : Y(last[1]) + 4;
    s.appendChild(svg("text", { class: "endlabel", x: X(last[0]) + 8, y: endY }, usd(last[1])));
    const cross = svg("line", { class: "crosshair", x1: 0, x2: 0, y1: m.t, y2: H - m.b, visibility: "hidden" });
    const hoverDot = svg("circle", { class: "end-dot", r: 4, visibility: "hidden" });
    s.appendChild(cross);
    s.appendChild(hoverDot);
    const hit = svg("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent", tabindex: "0" });
    s.appendChild(hit);
    box.appendChild(s);
    const tip = tooltip(box);
    const pick = (px) => {
      let best = 0, bd = Infinity;
      for (let i = 0; i < points.length; i++) {
        const dd = Math.abs(X(points[i][0]) - px);
        if (dd < bd) { bd = dd; best = i; }
      }
      return best;
    };
    const showAt = (i) => {
      const p = points[i];
      const cx = X(p[0]), cy = Y(p[1]);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      hoverDot.setAttribute("cx", cx); hoverDot.setAttribute("cy", cy); hoverDot.setAttribute("visibility", "visible");
      const scale = box.clientWidth / W;
      tip.show(cx * scale, cy * scale, usd(p[1]), when(p[0]), cssVar("--series-1"));
    };
    const scrub = (ev) => {
      const r = s.getBoundingClientRect();
      showAt(pick(((ev.clientX - r.left) / r.width) * W));
    };
    hit.addEventListener("pointermove", scrub);
    hit.addEventListener("pointerdown", scrub);
    hit.addEventListener("pointerleave", (ev) => {
      if (ev.pointerType === "touch") return; // finger lifted: leave the reading on screen
      cross.setAttribute("visibility", "hidden"); hoverDot.setAttribute("visibility", "hidden"); tip.hide();
    });
    hit.addEventListener("focus", () => showAt(points.length - 1));
    hit.addEventListener("blur", () => { tip.hide(); cross.setAttribute("visibility", "hidden"); hoverDot.setAttribute("visibility", "hidden"); });

    const tb = el("table");
    tableBox.replaceChildren(tb);
    tb.id = "equity-table-inner";
    const step = Math.max(1, Math.floor(points.length / 40));
    const sample = points.filter((_, i) => i % step === 0 || i === points.length - 1).reverse();
    table("equity-table-inner", [
      { label: "Time", value: (p) => when(p[0]) },
      { label: "Equity", num: true, value: (p) => usd(p[1]) },
    ], sample, "No data", { cards: false });
  }

  // ---------- daily realized P&L columns ----------
  function renderDaily(rows) {
    const box = $("daily-chart");
    box.replaceChildren();
    const limit = state.hours > 0 ? Math.max(1, Math.ceil(state.hours / 24)) : 30;
    rows = rows.slice(-limit);
    if (!rows.length) {
      box.appendChild(el("div", { class: "empty" }, "No settled positions yet. Daily markets resolve shortly after local midnight."));
      $("daily-table").replaceChildren();
      return;
    }
    const narrow = box.clientWidth < 520;
    const W = Math.max(260, box.clientWidth), H = narrow ? 180 : 250;
    const m = { l: narrow ? 48 : 56, r: 12, t: 18, b: 26 };
    const vals = rows.map((r) => r.pnl);
    const yt = niceTicks(Math.min(0, ...vals), Math.max(0, ...vals), 4);
    const Y = (v) => m.t + (1 - (v - yt.lo) / (yt.hi - yt.lo)) * (H - m.t - m.b);
    const band = (W - m.l - m.r) / rows.length;
    const bw = Math.min(24, band * 0.6);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, height: String(H), role: "img", "aria-label": "Realized profit and loss by day" });
    for (const v of yt.ticks) {
      s.appendChild(svg("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }));
      s.appendChild(svg("text", { class: "tick", x: m.l - 8, y: Y(v) + 4, "text-anchor": "end" }, tickLabel(v)));
    }
    const tip = tooltip(box);
    const every = Math.ceil(rows.length / Math.max(2, Math.floor((W - m.l - m.r) / 56)));
    rows.forEach((r, i) => {
      const cx = m.l + band * i + band / 2;
      const x = cx - bw / 2;
      const y0 = Y(0), y1 = Y(r.pnl);
      const h = Math.abs(y1 - y0);
      const rad = Math.min(4, h / 2, bw / 2);
      let d;
      if (r.pnl >= 0) {
        d = `M${x},${y0}L${x},${y1 + rad}Q${x},${y1} ${x + rad},${y1}L${x + bw - rad},${y1}Q${x + bw},${y1} ${x + bw},${y1 + rad}L${x + bw},${y0}Z`;
      } else {
        d = `M${x},${y0}L${x},${y1 - rad}Q${x},${y1} ${x + rad},${y1}L${x + bw - rad},${y1}Q${x + bw},${y1} ${x + bw},${y1 - rad}L${x + bw},${y0}Z`;
      }
      const g = svg("g");
      const vis = svg("path", { d, class: "bar-vis " + (r.pnl >= 0 ? "bar-gain" : "bar-loss") });
      const hitR = svg("rect", { class: "bar-hit", x: cx - band / 2, y: m.t, width: band, height: H - m.t - m.b, tabindex: "0" });
      const label = `${r.d} · ${r.w} won, ${r.l} lost`;
      const on = () => { vis.classList.add("active"); const sc = box.clientWidth / W; tip.show(cx * sc, Math.min(y0, y1) * sc, usd(r.pnl, true), label, cssVar(r.pnl >= 0 ? "--gain" : "--loss")); };
      const off = () => { vis.classList.remove("active"); tip.hide(); };
      hitR.addEventListener("pointerenter", on); hitR.addEventListener("pointerdown", on);
      hitR.addEventListener("pointerleave", (ev) => { if (ev.pointerType !== "touch") off(); });
      hitR.addEventListener("focus", on); hitR.addEventListener("blur", off);
      g.appendChild(vis);
      g.appendChild(hitR);
      s.appendChild(g);
      if (i % every === 0 || i === rows.length - 1) {
        s.appendChild(svg("text", { class: "tick", x: cx, y: H - 6, "text-anchor": "middle" }, r.d.slice(5)));
      }
    });
    s.appendChild(svg("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: Y(0), y2: Y(0) }));
    const lastR = rows[rows.length - 1];
    const lx = m.l + band * (rows.length - 1) + band / 2;
    const ly = lastR.pnl >= 0 ? Y(lastR.pnl) - 6 : Y(lastR.pnl) + 14;
    s.appendChild(svg("text", { class: "endlabel", x: lx, y: ly, "text-anchor": "middle" }, usd(lastR.pnl, true)));
    box.appendChild(s);

    const tb = el("table");
    tb.id = "daily-table-inner";
    $("daily-table").replaceChildren(tb);
    table("daily-table-inner", [
      { label: "Day (UTC)", value: (r) => r.d },
      { label: "Won", num: true, value: (r) => r.w },
      { label: "Lost", num: true, value: (r) => r.l },
      { label: "Realized P&L", num: true, value: (r) => usd(r.pnl, true), cls: (r) => signCls(r.pnl) },
    ], rows.slice().reverse(), "No data", { cards: false });
  }

  // ---------- tables ----------
  const marketName = (r) => `${r.city} · ${kindName(r.kind)} · ${(r.day || "").slice(5)}`;

  function renderOpen(rows) {
    $("open-count").textContent = rows.length ? `(${rows.length})` : "";
    table("open-table", [
      { label: "Market", title: true, value: marketName, extra: (r) => `${r.label} ${r.outcome}` },
      { label: "Bucket", minor: true, value: (r) => r.label },
      { label: "Side", minor: true, value: (r) => el("span", { class: "side" }, r.outcome) },
      { label: "Shares", num: true, minor: true, value: (r) => num(r.shares) },
      { label: "Avg cost", num: true, value: (r) => cents(r.cost / Math.max(r.shares, 1e-9)) },
      { label: "Mark", num: true, value: (r) => cents(r.last_mark) },
      { label: "Model", num: true, value: (r) => pct(r.last_fair) },
      { label: "Cost", num: true, value: (r) => usd(r.cost) },
      { label: "Unrealized", num: true, value: (r) => (r.last_mark === null ? "—" : usd(r.shares * r.last_mark - r.cost, true)), cls: (r) => (r.last_mark === null ? "" : signCls(r.shares * r.last_mark - r.cost)) },
      { label: "Status", value: (r) => (r.provisional === "W" ? pill("win", "Won (awaiting payout)") : r.provisional === "L" ? pill("loss", "Lost (awaiting payout)") : pill("open", "Open")) },
    ], rows, "No open positions.");
  }

  function renderClosed(rows) {
    table("closed-table", [
      { label: "Market", title: true, value: marketName, extra: (r) => `${r.label} ${r.outcome}` },
      { label: "Bucket", minor: true, value: (r) => r.label },
      { label: "Side", minor: true, value: (r) => r.outcome },
      { label: "Result", value: (r) => (r.status === "sold" ? pill(r.realized > 0 ? "win" : "loss", r.realized > 0 ? "Sold +" : "Sold −") : r.realized > 0 ? pill("win", "Won") : pill("loss", "Lost")) },
      { label: "P&L", num: true, value: (r) => usd(r.realized, true), cls: (r) => signCls(r.realized) },
      { label: "Closed", value: (r) => (r.closed_ts ? when(r.closed_ts) : "—") },
    ], rows, "Nothing settled yet.");
  }

  function renderTrades(rows) {
    table("trades-table", [
      { label: "Time", value: (r) => when(r.ts) },
      { label: "Market", title: true, value: (r) => (r.city ? marketName(r) : r.event_id), extra: (r) => `${r.label} ${r.side} ${r.outcome}` },
      { label: "Bucket", minor: true, value: (r) => r.label },
      { label: "Action", minor: true, value: (r) => `${r.side} ${r.outcome}` },
      { label: "Shares", num: true, minor: true, value: (r) => num(r.shares) },
      { label: "Price", num: true, value: (r) => cents(r.price) },
      { label: "Cash", num: true, value: (r) => usd(r.cash_delta, true), cls: (r) => signCls(r.cash_delta) },
      { label: "Why", wrap: true, minor: true, value: (r) => r.reason },
    ], rows.slice(0, 60), "No trades yet.");
  }

  function renderSignals(rows) {
    const shown = rows.filter((r) => r.action === "candidate").concat(rows.filter((r) => r.action !== "candidate")).slice(0, 25);
    table("signals-table", [
      { label: "Market", title: true, value: marketName, extra: (r) => `${r.label} ${r.outcome}` },
      { label: "Bucket", minor: true, value: (r) => r.label },
      { label: "Side", minor: true, value: (r) => r.outcome },
      { label: "Model", num: true, value: (r) => pct(r.p_model) },
      { label: "Fair", num: true, value: (r) => pct(r.p_fair) },
      { label: "Ask", num: true, value: (r) => cents(r.price) },
      { label: "Edge", num: true, value: (r) => (r.edge === null ? "—" : (r.edge * 100).toFixed(1) + "¢"), cls: (r) => (r.action === "candidate" ? "pos" : "muted") },
      { label: "Status", value: (r) => (r.action === "candidate" ? pill(r.note && r.note.startsWith("LOCKED") ? "locked" : "win", r.note && r.note.startsWith("LOCKED") ? "Locked-in" : "Candidate") : el("span", { class: "muted", title: r.action === "watch" ? r.note : "" }, r.action === "skip" ? "Skipped" : r.action === "watch" ? "Watching" : "No edge")) },
      { label: "Note", wrap: true, minor: true, value: (r) => r.note },
    ], shown, "Waiting for the first pricing cycle…");
  }

  function renderHealth(data) {
    const box = $("health");
    box.replaceChildren();
    $("health-summary").textContent = `Health: ${data.errors.length} recent errors · ${data.rejected.length} markets refused (rules not recognised)`;
    const h3 = el("h3", { class: "muted" }, "Recent errors");
    const ul = el("ul", { class: "errlist" });
    for (const e of data.errors) ul.appendChild(el("li", {}, `${when(e.ts)} — ${e.source}: ${e.message}`));
    if (!data.errors.length) ul.appendChild(el("li", {}, "None."));
    const h3b = el("h3", { class: "muted" }, "Refused markets");
    const ul2 = el("ul", { class: "errlist" });
    for (const r of data.rejected) ul2.appendChild(el("li", {}, r));
    if (!data.rejected.length) ul2.appendChild(el("li", {}, "None."));
    box.append(h3, ul, h3b, ul2);
  }

  function renderSummary(s) {
    state.summary = s;
    const badge = $("mode-badge");
    badge.textContent = s.mode === "live" ? "LIVE · real money" : "PAPER · simulated";
    badge.className = "badge" + (s.mode === "live" ? " live" : "");
    const hb = $("hb");
    const btn = $("pause-btn");
    if (!s.has_data) {
      hb.className = "hb";
      $("hb-text").textContent = "no data yet: start the bot with  python -m wxbot run";
      btn.disabled = true;
      return;
    }
    const age = s.heartbeat_ts ? Date.now() / 1000 - s.heartbeat_ts : Infinity;
    const stale = age > Math.max(600, 4 * ((s.heartbeat && s.heartbeat.cycle_ms) || 0) / 1000);
    hb.className = "hb " + (stale ? "stale" : "ok");
    $("hb-text").textContent = s.heartbeat_ts ? (stale ? "not responding · " : "running · ") + ago(s.heartbeat_ts) : "waiting for first cycle";
    $("hb").title = s.heartbeat_ts ? "last completed cycle: " + when(s.heartbeat_ts) : "";
    btn.disabled = false;
    btn.textContent = s.paused ? "Resume trading" : "Pause trading";
    btn.classList.toggle("on", !!s.paused);

    const alerts = [];
    if (s.paused) alerts.push("Trading is paused. Positions are still tracked and settled.");
    if (s.halted_today) alerts.push("Daily loss limit reached: no new trades until 00:00 UTC.");
    if (stale && s.heartbeat_ts) alerts.push("The bot has not completed a cycle recently. Check the terminal running it.");
    const hbd = s.heartbeat || {};
    if (hbd.clock_skew_s != null && Math.abs(hbd.clock_skew_s) > 120) alerts.push("This computer's clock is " + Math.round(Math.abs(hbd.clock_skew_s)) + "s " + (hbd.clock_skew_s > 0 ? "fast" : "slow") + ": trading is paused until it syncs (check NTP).");
    if (hbd.forecast_blocked_until) alerts.push("Weather API rate limit reached: forecasts paused until " + new Date(hbd.forecast_blocked_until).toLocaleTimeString() + ". No forecast-based trades until then.");
    $("alert").hidden = !alerts.length;
    $("alert-text").textContent = alerts.join("  ");

    $("equity").textContent = usd(s.equity);
    const tp = s.total_pnl;
    const tpEl = $("total-pnl");
    tpEl.textContent = tp === null ? "—" : `${usd(tp, true)} (${pct(s.start_equity ? tp / s.start_equity : null)}) since start`;
    tpEl.className = "delta " + (tp > 1e-9 ? "up" : tp < -1e-9 ? "down" : "");
    setText("t-wl", `${s.wins} / ${s.losses}`);
    setText("t-wl-foot", s.win_rate === null ? "no settled positions yet" : `${pct(s.win_rate, 0)} win rate`);
    setText("t-real", usd(s.realized, true), signCls(s.realized));
    setText("t-unreal", usd(s.unrealized, true), signCls(s.unrealized));
    setText("t-today", usd(s.today_pnl, true), signCls(s.today_pnl));
    setText("t-open", String(s.open_positions));
    setText("t-open-foot", `${usd(s.exposure)} at risk`);
    setText("t-cash", usd(s.cash));
    setText("t-trades", `${s.trades} trades`);
    const b = s.brier || {};
    setText("t-brier", b.model_paired !== null && b.model_paired !== undefined ? num(b.model_paired, 3) : b.model !== null && b.model !== undefined ? num(b.model, 3) : "—");
    const bl = hbd.blend;
    const blendTxt = bl && bl.weight !== undefined ? ` · decisions weight model ${pct(bl.weight, 0)}${bl.events ? ` (learned, ${bl.events} events)` : " (default)"}` : "";
    setText("t-brier-foot", (b.events ? `${b.events} resolved events · lower is better` : "needs resolved events") + blendTxt);
    setText("t-mbrier", b.market_paired !== null && b.market_paired !== undefined ? num(b.market_paired, 3) : "—");
    const beats = b.model_paired !== null && b.market_paired !== null && b.paired_events;
    setText("t-mbrier-foot", beats ? (b.model_paired < b.market_paired ? `model better on ${b.paired_events} events` : `market better on ${b.paired_events} events`) : "same events, market prices");
  }

  // ---------- refresh loop ----------
  async function refresh() {
    try {
      const [s, eq, daily, open, closed, trades, signals, health] = await Promise.all([
        getJSON("/api/summary"), getJSON("/api/equity?hours=" + state.hours), getJSON("/api/daily"),
        getJSON("/api/positions?status=open"), getJSON("/api/positions?status=closed"), getJSON("/api/trades"),
        getJSON("/api/signals"), getJSON("/api/errors"),
      ]);
      renderSummary(s);
      renderEquity(eq, s.start_equity);
      renderDaily(daily);
      renderOpen(open);
      renderClosed(closed);
      renderTrades(trades);
      renderSignals(signals);
      renderHealth(health);
    } catch (e) {
      $("hb").className = "hb stale";
      $("hb-text").textContent = "dashboard cannot reach its server";
    }
  }

  $("pause-btn").addEventListener("click", async () => {
    const action = state.summary && state.summary.paused ? "resume" : "pause";
    const btn = $("pause-btn");
    btn.disabled = true;
    try {
      await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json", "X-Control-Token": TOKEN }, body: JSON.stringify({ action }) });
    } finally {
      await refresh();
    }
  });
  for (const b of document.querySelectorAll("#range button")) {
    b.addEventListener("click", () => {
      state.hours = Number(b.dataset.hours);
      for (const o of document.querySelectorAll("#range button")) o.setAttribute("aria-pressed", String(o === b));
      $("equity-chart").classList.add("loading");
      refresh().finally(() => $("equity-chart").classList.remove("loading"));
    });
  }
  for (const b of document.querySelectorAll("[data-toggle]")) {
    b.addEventListener("click", () => {
      const t = $(b.dataset.toggle);
      t.hidden = !t.hidden;
      b.textContent = t.hidden ? "Show table" : "Hide table";
    });
  }
  let resizeTimer;
  let lastWidth = window.innerWidth;
  window.addEventListener("resize", () => {
    if (window.innerWidth === lastWidth) return;
    lastWidth = window.innerWidth;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(refresh, 200);
  });
  refresh();
  setInterval(refresh, 10000);
})();
