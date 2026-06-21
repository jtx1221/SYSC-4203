"use strict";

const $ = (s) => document.querySelector(s);
const api = async (path, opts) => {
  const res = await fetch(path, opts);
  if (res.status === 204) return null;
  if (!res.ok) throw new Error((await res.text()) || res.status);
  return res.json();
};
const money = (n) => `$${Number(n).toFixed(2)}`;

let CONFIG = {};

async function loadAll() {
  await Promise.all([loadBankroll(), loadOpps(), loadBooks(), loadBets()]);
}

async function loadConfig() {
  CONFIG = await api("/api/config");
  $("#provider").textContent = `· ${CONFIG.provider}` + (CONFIG.provider === "sample" ? " (demo data)" : "");
}

async function loadBankroll() {
  const b = await api("/api/bankroll/summary");
  $("#bankroll").textContent = money(b.total_balance);
  $("#exposure").textContent = money(b.open_exposure);
  const pnl = $("#pnl");
  pnl.textContent = money(b.realized_pnl);
  pnl.style.color = b.realized_pnl >= 0 ? "var(--good)" : "var(--bad)";
}

async function loadOpps() {
  const only = $("#actionable-only").checked;
  const opps = await api(`/api/opportunities?status=open&actionable_only=${only}`);
  const tbody = $("#opps tbody");
  tbody.innerHTML = "";
  $("#opps-empty").style.display = opps.length ? "none" : "block";
  for (const o of opps) {
    const tr = document.createElement("tr");
    const legHtml = o.legs.map((l) =>
      `<div class="leg">${l.stake ? `<b>${money(l.stake)}</b> → ` : ""}${l.book} @ ${l.odds}` +
      (l.fair_odds ? ` <span class="muted">(fair ${l.fair_odds})</span>` : "") +
      ` <span class="muted">${l.outcome}</span></div>`).join("");
    tr.innerHTML = `
      <td><span class="pill ${o.kind}">${o.kind.toUpperCase()}</span>
          ${o.actionable ? '<span class="pill actionable">yours</span>' : '<span class="pill watch">watch</span>'}</td>
      <td>${o.event}</td>
      <td class="muted">${o.sport}</td>
      <td class="margin">${o.margin_pct.toFixed(2)}%</td>
      <td>${legHtml}</td>
      <td class="r">${o.est_profit != null ? money(o.est_profit) : "—"}</td>
      <td></td>`;
    const take = document.createElement("button");
    take.className = "mini good";
    take.textContent = "Log bets";
    take.title = "Record these legs as placed bets";
    take.onclick = async () => {
      await api(`/api/opportunities/${o.id}/take`, { method: "POST" });
      loadAll();
    };
    tr.lastElementChild.appendChild(take);
    tbody.appendChild(tr);
  }
}

async function loadBooks() {
  const books = await api("/api/books");
  const tbody = $("#books tbody");
  tbody.innerHTML = "";
  for (const b of books) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${b.name || b.key}</td><td class="r">${money(b.balance)}</td>
      <td>${b.limited ? '<span class="pill watch">limited</span>' : "✅"}</td><td></td>`;
    const actions = document.createElement("div");
    actions.className = "row-actions";
    const lim = document.createElement("button");
    lim.className = "mini secondary";
    lim.textContent = b.limited ? "un-limit" : "limit";
    lim.onclick = async () => {
      await api(`/api/books/${b.id}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limited: !b.limited }) });
      loadBooks();
    };
    const del = document.createElement("button");
    del.className = "mini danger";
    del.textContent = "✕";
    del.onclick = async () => { await api(`/api/books/${b.id}`, { method: "DELETE" }); loadAll(); };
    actions.append(lim, del);
    tr.lastElementChild.appendChild(actions);
    tbody.appendChild(tr);
  }
}

async function loadBets() {
  const bets = await api("/api/bets");
  const tbody = $("#bets tbody");
  tbody.innerHTML = "";
  $("#bets-empty").style.display = bets.length ? "none" : "block";
  for (const bet of bets) {
    const tr = document.createElement("tr");
    const pnlColor = bet.profit > 0 ? "var(--good)" : bet.profit < 0 ? "var(--bad)" : "var(--muted)";
    tr.innerHTML = `<td>${bet.event}</td><td>${bet.outcome} @ ${bet.odds}</td>
      <td class="muted">${bet.book_key}</td><td class="r">${money(bet.stake)}</td>
      <td>${bet.status}</td><td class="r" style="color:${pnlColor}">${money(bet.profit)}</td><td></td>`;
    if (bet.status === "pending") {
      const actions = document.createElement("div");
      actions.className = "row-actions";
      for (const [label, result, cls] of [["W","won","good"],["L","lost","danger"],["V","void","secondary"]]) {
        const btn = document.createElement("button");
        btn.className = `mini ${cls}`;
        btn.textContent = label;
        btn.onclick = async () => {
          await api(`/api/bets/${bet.id}/settle?result=${result}`, { method: "POST" });
          loadAll();
        };
        actions.appendChild(btn);
      }
      tr.lastElementChild.appendChild(actions);
    }
    tbody.appendChild(tr);
  }
}

// add-book modal
$("#add-book").onclick = () => $("#book-modal").classList.remove("hidden");
$("#bk-cancel").onclick = () => $("#book-modal").classList.add("hidden");
$("#bk-save").onclick = async () => {
  await api("/api/books", { method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      key: $("#bk-key").value,
      balance: parseFloat($("#bk-balance").value) || 0,
      commission: parseFloat($("#bk-commission").value) || 0,
    }) });
  $("#book-modal").classList.add("hidden");
  $("#bk-key").value = "";
  loadAll();
};

$("#scan-now").onclick = async () => {
  $("#scan-now").textContent = "Scanning…";
  try { await api("/api/scan", { method: "POST" }); await loadAll(); }
  finally { $("#scan-now").textContent = "Scan now"; }
};
$("#actionable-only").onchange = loadOpps;

loadConfig().then(loadAll);
setInterval(loadAll, 30000);
