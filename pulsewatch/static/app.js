// Plain JS, no framework: fetch /status every 10 s and redraw the table.
// textContent (never innerHTML) for values from the API, so a target name
// can't inject HTML into the page.
function cell(text, className) {
  const td = document.createElement("td");
  td.textContent = text;
  if (className) td.className = className;
  return td;
}

function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  return s < 60 ? `${s}s ago` : `${Math.round(s / 60)}m ago`;
}

function duration(seconds) {
  if (seconds == null) return "ongoing";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

async function refreshIncidents() {
  const resp = await fetch("incidents?limit=10");
  const incidents = await resp.json();
  const body = document.getElementById("incidents");
  body.replaceChildren();
  if (incidents.length === 0) {
    const tr = document.createElement("tr");
    const td = cell("No incidents recorded", "muted");
    td.colSpan = 4;
    tr.appendChild(td);
    body.appendChild(tr);
    return;
  }
  for (const inc of incidents) {
    const tr = document.createElement("tr");
    tr.appendChild(cell(inc.target));
    tr.appendChild(cell(new Date(inc.started_at * 1000).toLocaleString()));
    tr.appendChild(cell(duration(inc.duration_s), inc.ended_at == null ? "err" : "num"));
    tr.appendChild(cell(inc.reason || "–", "muted"));
    body.appendChild(tr);
  }
}

async function refresh() {
  try {
    const resp = await fetch("status");
    const targets = await resp.json();
    const rows = document.getElementById("rows");
    rows.replaceChildren();

    for (const t of targets) {
      const tr = document.createElement("tr");
      tr.appendChild(cell(t.target));

      const stateTd = document.createElement("td");
      const pill = document.createElement("span");
      pill.className = `pill ${t.state}`;
      pill.textContent = t.state;
      stateTd.appendChild(pill);
      if (t.state === "down" && t.last_error) {
        const err = document.createElement("div");
        err.className = "err";
        err.textContent = t.last_error;
        stateTd.appendChild(err);
      }
      tr.appendChild(stateTd);

      tr.appendChild(cell(t.uptime_24h_pct == null ? "–" : `${t.uptime_24h_pct}%`, "num"));
      tr.appendChild(cell(t.last_latency_ms == null ? "–" : `${Math.round(t.last_latency_ms)} ms`, "num"));
      tr.appendChild(cell(ago(t.last_checked)));
      rows.appendChild(tr);
    }

    const down = targets.filter(t => t.state === "down").length;
    document.getElementById("summary").textContent =
      down === 0 ? `All ${targets.length} targets up` : `${down} of ${targets.length} targets down`;
    await refreshIncidents();
  } catch (e) {
    document.getElementById("summary").textContent = "Can't reach the pulsewatch API";
  }
}

refresh();
setInterval(refresh, 10000);
