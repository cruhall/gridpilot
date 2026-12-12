const $ = (s) => document.querySelector(s);
const gbp = (x) => (x < 0 ? "−£" : "£") + Math.abs(x).toFixed(2);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const state = { date: new Date().toISOString().slice(0, 10), charts: {} };

const COLORS = { ink: "#1c2321", accent: "#0f7b5f", accentSoft: "rgba(15,123,95,0.55)", warn: "rgba(194,65,12,0.55)", sun: "#e0a800", muted: "#9aa19e" };
Chart.defaults.font.family = getComputedStyle(document.documentElement).fontFamily;
Chart.defaults.color = "#6b726f";

async function api(path, body) {
  const opts = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function kpi(label, value, cls = "") {
  return `<div class="kpi ${cls}"><div class="v">${value}</div><div class="l">${label}</div></div>`;
}

function chart(id, config) {
  state.charts[id]?.destroy();
  state.charts[id] = new Chart($(id), config);
}

async function load() {
  const data = await api(`/api/fleet?date=${state.date}`);
  const s = data.summary;
  $("#now").textContent = `as of ${s.now}`;
  $("#kpis").innerHTML = [
    kpi("sites online", `${s.online}/${s.sites}`, s.online < s.sites ? "bad" : ""),
    kpi("fleet capacity", `${(s.capacity_mwh * 1000).toFixed(0)} kWh`),
    kpi("better than default settings today", gbp(s.uplift_vs_default_gbp), "good"),
    kpi("fleet energy cost today", gbp(s.cost_optimised_gbp)),
    kpi("at risk from open alerts", `${gbp(s.expected_loss_gbp_day)}/day`, s.open_alerts ? "bad" : ""),
    kpi(`peak capability ${s.peak_window}`, `${s.sustained_peak_discharge_kw} kW`),
  ].join("");

  const ser = data.series;
  chart("#fleetChart", {
    data: {
      labels: ser.labels,
      datasets: [
        { type: "bar", label: "Fleet battery (kW)", data: ser.fleet_battery_kw, yAxisID: "kw",
          backgroundColor: ser.fleet_battery_kw.map((v) => (v >= 0 ? COLORS.accentSoft : COLORS.warn)) },
        { type: "line", label: "Import price (p/kWh)", data: ser.import_p_kwh, yAxisID: "p", borderColor: COLORS.ink, pointRadius: 0, tension: 0.3, borderWidth: 2 },
        { type: "line", label: "Fleet solar (kW)", data: ser.fleet_pv_kw, yAxisID: "kw", borderColor: COLORS.sun, pointRadius: 0, borderDash: [4, 4], borderWidth: 1.5 },
      ],
    },
    options: {
      interaction: { mode: "index", intersect: false },
      scales: { kw: { position: "left", title: { display: true, text: "kW" } },
                p: { position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "p/kWh" } },
                x: { ticks: { maxTicksLimit: 12 } } },
      plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } },
    },
  });

  const alerts = await api(`/api/alerts?date=${state.date}`);
  $("#alerts").innerHTML = alerts.length ? alerts.map((a) => `
    <li data-site="${a.site_id}">
      <div class="top"><span>${a.site_id} · ${a.kind.replace("_", " ")}</span><span class="pill ${a.severity}">${gbp(a.expected_loss_gbp_day)}/day</span></div>
      <div class="ev">${esc(a.evidence)}</div>
      <div class="act">→ ${esc(a.action)}</div>
    </li>`).join("") : "<li>No open alerts.</li>";

  $("#sites tbody").innerHTML = data.sites.map((x) => `
    <tr data-site="${x.site_id}">
      <td><b>${x.site_id}</b></td><td>${x.region}</td><td>${x.battery_model}</td><td>${x.pv_kwp ? x.pv_kwp + " kWp" : "–"}</td>
      <td>${gbp(x.self_consumption_gbp)}</td><td>${gbp(x.optimised_gbp)}</td><td class="good">${gbp(x.uplift_vs_default_gbp)}</td>
      <td>${x.alerts ? `<span class="pill high">${x.alerts} alert</span>` : ""}</td>
    </tr>`).join("");
}

async function showSite(id) {
  const d = await api(`/api/sites/${id}?date=${state.date}`);
  $("#siteCard").hidden = false;
  $("#siteTitle").textContent = `${d.site_id} · ${d.region}`;
  $("#siteSub").textContent = `${d.battery_model} (${d.capacity_kwh} kWh, ${d.max_power_kw} kW) · ${d.pv_kwp} kWp solar · `
    + `optimised ${gbp(d.savings.optimised_gbp)} vs default ${gbp(d.savings.self_consumption_gbp)} vs no battery ${gbp(d.savings.no_battery_gbp)}`;
  const labels = Array.from({ length: 48 }, (_, t) => `${String(t >> 1).padStart(2, "0")}:${t % 2 ? "30" : "00"}`);
  chart("#siteChart", {
    data: {
      labels,
      datasets: [
        { type: "bar", label: "Battery (kW)", data: d.schedule.battery_kw, yAxisID: "kw",
          backgroundColor: d.schedule.battery_kw.map((v) => (v >= 0 ? COLORS.accentSoft : COLORS.warn)) },
        { type: "line", label: "Home load (kW)", data: d.load_kw, yAxisID: "kw", borderColor: COLORS.ink, pointRadius: 0, borderWidth: 1.5 },
        { type: "line", label: "Solar (kW)", data: d.pv_kw, yAxisID: "kw", borderColor: COLORS.sun, pointRadius: 0, borderWidth: 1.5 },
        { type: "line", label: "State of charge (kWh)", data: d.schedule.soc_kwh.slice(1), yAxisID: "soc", borderColor: COLORS.accent, pointRadius: 0, borderWidth: 2, fill: false },
      ],
    },
    options: {
      interaction: { mode: "index", intersect: false },
      scales: { kw: { position: "left", title: { display: true, text: "kW" } },
                soc: { position: "right", min: 0, max: d.capacity_kwh, grid: { drawOnChartArea: false }, title: { display: true, text: "kWh stored" } },
                x: { ticks: { maxTicksLimit: 12 } } },
      plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } },
    },
  });
  $("#siteCard").scrollIntoView({ behavior: "smooth", block: "start" });
}

function addMsg(cls, html) {
  const el = document.createElement("div");
  el.className = `msg ${cls}`;
  el.innerHTML = html;
  $("#chat").append(el);
  $("#chat").scrollTop = $("#chat").scrollHeight;
  return el;
}

async function askCopilot(q) {
  addMsg("me", esc(q));
  const pending = addMsg("bot", "…");
  try {
    const r = await api("/api/copilot", { question: q, date: state.date });
    const tools = r.tools_used.map((t) => t.tool).join(", ");
    pending.innerHTML = `${esc(r.answer)}<div class="tools">${r.mode} · ${tools}${r.note ? " · " + esc(r.note) : ""}</div>`;
    $("#mode").textContent = r.mode === "claude" ? "Answers come from Claude, grounded in live tool calls." : "Offline mode: set ANTHROPIC_API_KEY to use Claude.";
  } catch (e) {
    pending.textContent = "Something went wrong: " + e.message;
  }
}

function initFlex() {
  const opts = Array.from({ length: 49 }, (_, t) => `<option value="${t}">${String((t >> 1) % 24).padStart(2, "0")}:${t % 2 ? "30" : "00"}</option>`);
  $("#fs").innerHTML = opts.slice(0, 48).join("");
  $("#fe").innerHTML = opts.slice(1).join("");
  $("#fs").value = 34; $("#fe").value = 36;
  $("#flex").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#flexOut").textContent = "Re-optimising the fleet…";
    try {
      const r = await api("/api/flex", { start_slot: +$("#fs").value, end_slot: +$("#fe").value, price_p_kwh: +$("#fp").value, date: state.date });
      const row = (l, v, c = "") => `<div class="stat"><span>${l}</span><b class="${c}">${v}</b></div>`;
      $("#flexOut").innerHTML = row("Sites dispatched", `${r.sites_dispatched} (${r.sites_excluded.length} unhealthy excluded)`)
        + row("Energy delivered", `${r.delivered_kwh} kWh · ~${r.average_kw} kW`)
        + row("Event revenue", gbp(r.revenue_gbp))
        + row("Arbitrage given up", gbp(r.opportunity_cost_gbp), "bad")
        + row("Net gain", gbp(r.net_gain_gbp), r.net_gain_gbp >= 0 ? "good" : "bad");
    } catch (err) {
      $("#flexOut").textContent = err.message;
    }
  });
}

document.addEventListener("click", (e) => {
  const site = e.target.closest("[data-site]");
  if (site) showSite(site.dataset.site);
  const chip = e.target.closest("[data-q]");
  if (chip) askCopilot(chip.dataset.q);
});
$("#ask").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#q").value.trim();
  if (q) { $("#q").value = ""; askCopilot(q); }
});
$("#date").value = state.date;
$("#date").addEventListener("change", (e) => { state.date = e.target.value; load(); });
initFlex();
load();
