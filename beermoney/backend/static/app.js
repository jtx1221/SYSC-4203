"use strict";

const $ = (sel) => document.querySelector(sel);
const api = async (path, opts) => {
  const res = await fetch(path, opts);
  if (res.status === 204) return null;
  if (!res.ok) throw new Error((await res.text()) || res.status);
  return res.json();
};

let CATALOG = [];
let trendChart = null;

async function loadAll() {
  await Promise.all([loadSummary(), loadAccounts(), loadAlerts(), loadTrend()]);
}

async function loadSummary() {
  const data = await api("/api/earnings/summary");
  $("#total").textContent = `$${data.total_usd.toFixed(2)}`;
  const tbody = $("#summary tbody");
  tbody.innerHTML = "";
  for (const r of data.accounts) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${r.name}</td><td>${r.label || "—"}</td>
      <td><span class="pill ${r.last_status}">${r.last_status}</span></td>
      <td class="r">$${r.balance_usd.toFixed(2)}</td>`;
    tbody.appendChild(tr);
  }
}

async function loadAccounts() {
  const accounts = await api("/api/accounts");
  const tbody = $("#accounts tbody");
  tbody.innerHTML = "";
  for (const a of accounts) {
    const tr = document.createElement("tr");
    const cstat = a.container_status
      ? `<span class="pill ${a.container_status}">${a.container_status}</span>`
      : "—";
    tr.innerHTML = `
      <td>${a.name}${a.canada_supported === false ? ' <span class="pill error">not CA</span>' : ""}</td>
      <td>${a.label || "—"}</td>
      <td>${a.container_name || "—"}</td>
      <td>${cstat}</td>
      <td><span class="pill ${a.last_status}">${a.last_status}</span></td>
      <td>${a.enabled ? "✅" : "⏸️"}</td>
      <td></td>`;
    const actions = tr.lastElementChild;
    if (a.container_name) {
      for (const act of ["start", "stop", "restart"]) {
        const b = document.createElement("button");
        b.className = "mini secondary";
        b.textContent = act;
        b.onclick = async () => {
          await api(`/api/containers/${a.container_name}/${act}`, { method: "POST" });
          loadAccounts();
        };
        actions.appendChild(b);
      }
    }
    const toggle = document.createElement("button");
    toggle.className = "mini secondary";
    toggle.textContent = a.enabled ? "disable" : "enable";
    toggle.onclick = async () => {
      await api(`/api/accounts/${a.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !a.enabled }),
      });
      loadAccounts();
    };
    actions.appendChild(toggle);

    const del = document.createElement("button");
    del.className = "mini danger";
    del.textContent = "✕";
    del.onclick = async () => {
      if (!confirm(`Delete account ${a.name}?`)) return;
      await api(`/api/accounts/${a.id}`, { method: "DELETE" });
      loadAll();
    };
    actions.appendChild(del);
    tbody.appendChild(tr);
  }
}

async function loadAlerts() {
  const alerts = await api("/api/alerts?unresolved_only=true");
  const box = $("#alerts");
  if (!alerts.length) {
    box.innerHTML = '<p class="muted">No open alerts. The bot will ping you here (and on Discord/Telegram) only when action is needed.</p>';
    return;
  }
  box.innerHTML = "";
  for (const a of alerts) {
    const div = document.createElement("div");
    div.className = `alert ${a.level}`;
    div.innerHTML = `<div><strong>${a.title}</strong><br><span class="muted small">${a.message}</span></div>`;
    const btn = document.createElement("button");
    btn.className = "mini secondary";
    btn.textContent = "Done";
    btn.onclick = async () => {
      await api(`/api/alerts/${a.id}/resolve`, { method: "POST" });
      loadAlerts();
    };
    div.appendChild(btn);
    box.appendChild(div);
  }
}

async function loadTrend() {
  const data = await api("/api/earnings/history?days=30");
  const labels = data.series.map((p) => p.date);
  const values = data.series.map((p) => p.total_usd);
  const ctx = $("#trend");
  if (trendChart) trendChart.destroy();
  trendChart = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [{
        label: "Total balance (USD)",
        data: values,
        borderColor: "#f5a623",
        backgroundColor: "rgba(245,166,35,.15)",
        fill: true, tension: 0.25, pointRadius: 2,
      }],
    },
    options: {
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#8b98a5" }, grid: { color: "#2a333f" } },
        y: { ticks: { color: "#8b98a5" }, grid: { color: "#2a333f" } },
      },
    },
  });
}

// ---------- add-account modal ----------
async function openModal() {
  if (!CATALOG.length) CATALOG = await api("/api/catalog");
  const sel = $("#m-app");
  sel.innerHTML = CATALOG.map((c) => `<option value="${c.key}">${c.name}</option>`).join("");
  sel.onchange = renderCredFields;
  renderCredFields();
  $("#modal").classList.remove("hidden");
}

function currentSpec() {
  return CATALOG.find((c) => c.key === $("#m-app").value);
}

function renderCredFields() {
  const spec = currentSpec();
  $("#m-notes").textContent = spec ? spec.notes : "";
  const box = $("#m-creds");
  box.innerHTML = "";
  for (const field of (spec?.credentials || [])) {
    const isSecret = /pass|token|key/i.test(field);
    const label = document.createElement("label");
    label.textContent = field.replace(/_/g, " ");
    const input = document.createElement("input");
    input.type = isSecret ? "password" : "text";
    input.dataset.field = field;
    label.appendChild(input);
    box.appendChild(label);
  }
}

async function saveAccount() {
  const spec = currentSpec();
  const credentials = {};
  document.querySelectorAll("#m-creds input").forEach((i) => {
    if (i.value) credentials[i.dataset.field] = i.value;
  });
  await api("/api/accounts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      app_key: spec.key,
      label: $("#m-label").value,
      container_name: $("#m-container").value || null,
      credentials,
    }),
  });
  $("#modal").classList.add("hidden");
  $("#m-label").value = "";
  $("#m-container").value = "";
  loadAll();
}

// ---------- wire up ----------
$("#poll-now").onclick = async () => {
  $("#poll-now").textContent = "Polling…";
  try { await api("/api/poll", { method: "POST" }); await loadAll(); }
  finally { $("#poll-now").textContent = "Poll now"; }
};
$("#add-account").onclick = openModal;
$("#m-cancel").onclick = () => $("#modal").classList.add("hidden");
$("#m-save").onclick = saveAccount;

loadAll();
setInterval(loadAll, 60000); // auto-refresh every minute
