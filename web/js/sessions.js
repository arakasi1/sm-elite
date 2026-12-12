// Fork feature (connection history). With [sessions] enabled, a Connections
// button in the header opens every link's session: who, on which node, when it
// connected and dropped, key-ups and talk time, and its class (Club, Partner,
// Linked with node roles, Member, Visitor). The server leaves IP addresses out
// for anyone below operator, so this page shows the IP column only when the
// response carries it.
// Fork feature (ISP lookup): operators also get an ISP column, with DB-IP's
// credit under the table, when the site has the ISP database (or rows saved
// while it had one).
//
// Loaded before app.js; uses its globals (state, $, api, BASE, nodeName,
// whenLabel, lengthLabel) only when called. app.js calls wireSessions at boot.
// The dialog is built on first use, so sites with it off get no new markup.

const SESSION_RANGES = [
  ["1", "Past hour"], ["3", "Past 3 hours"], ["12", "Past 12 hours"], ["24", "Past 24 hours"],
  ["48", "Past 48 hours"], ["168", "Past 7 days"], ["2160", "Past 90 days"],
];
const SESSION_CLASSES = [
  ["club", "Club"], ["partner", "Partner"], ["linked", "Linked"], ["member", "Member"], ["visitor", "Visitor"],
];
const SESSION_CLASS_LABEL = Object.fromEntries(SESSION_CLASSES);

function wireSessions() {
  const button = $("sessions-btn");
  if (!button || !state.boot?.sessions) return;
  button.hidden = false;
  button.addEventListener("click", openSessions);
}

// Fork feature (link classes): only hubs and repeaters dial Linked nodes, so a site without roles is offered no Linked.
function sessionsClasses() {
  return SESSION_CLASSES.filter(([key]) => key !== "linked" || state.boot?.network);
}

function sessionsSelect(id, label, options) {
  const select = document.createElement("select");
  select.id = id;
  select.setAttribute("aria-label", label);
  for (const [value, text] of options) select.append(new Option(text, value));
  select.addEventListener("change", () => loadSessions());
  return select;
}

function sessionsDialog() {
  let dialog = $("sessions-dialog");
  if (dialog) return dialog;
  dialog = document.createElement("dialog");
  dialog.id = "sessions-dialog";
  dialog.className = "wider";
  const title = Object.assign(document.createElement("h2"), { textContent: "Connection history" });
  const filters = document.createElement("div");
  filters.className = "file-bar";
  const range = sessionsSelect("sessions-range", "Time range", SESSION_RANGES);
  range.value = "24";
  const nodes = (state.boot.nodes || []).map((node) => [node.id, `On ${nodeName(node.id)}`]);
  filters.append(
    range,
    sessionsSelect("sessions-node", "Node", [["", "On any node"], ...nodes]),
    sessionsSelect("sessions-class", "Class", [["", "Any class"], ...sessionsClasses()]),
    sessionsSelect("sessions-state", "Active or ended", [["", "Active and ended"], ["active", "Active"], ["ended", "Ended"]]),
  );
  const tools = document.createElement("div");
  tools.className = "file-bar";
  const search = Object.assign(document.createElement("input"), { id: "sessions-filter", type: "search" });
  search.placeholder = "Search node, callsign or description";
  search.setAttribute("aria-label", "Search connection history");
  let typing = 0;
  search.addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(() => loadSessions(), 300);
  });
  const csvButton = Object.assign(document.createElement("button"), { type: "button", className: "ghost", textContent: "Download CSV" });
  csvButton.addEventListener("click", downloadSessions);
  const refresh = Object.assign(document.createElement("button"), { type: "button", className: "ghost", textContent: "Refresh" });
  refresh.addEventListener("click", () => loadSessions());
  tools.append(search, csvButton, refresh);
  const count = Object.assign(document.createElement("p"), { id: "sessions-count", className: "hint" });
  const table = Object.assign(document.createElement("div"), { id: "sessions-table", className: "db-table" });
  // DB-IP's licence (CC BY 4.0) asks for a link back wherever its data is shown.
  const credit = Object.assign(document.createElement("p"), { id: "sessions-credit", className: "hint", hidden: true });
  const dbip = Object.assign(document.createElement("a"), {
    href: "https://db-ip.com", target: "_blank", rel: "noopener noreferrer", textContent: "IP to ASN data by DB-IP",
  });
  credit.append("ISP: ", dbip, " (CC BY 4.0).");
  const actions = document.createElement("div");
  actions.className = "dialog-actions";
  const close = Object.assign(document.createElement("button"), { type: "button", className: "ghost", textContent: "Close" });
  close.addEventListener("click", () => dialog.close());
  actions.append(close);
  dialog.append(title, filters, tools, count, table, credit, actions);
  document.body.append(dialog);
  return dialog;
}

function openSessions() {
  sessionsDialog().showModal();
  loadSessions();
}

// The range, dropdowns and search as a query string, shared by the table and the CSV download.
function sessionsQuery() {
  const params = new URLSearchParams();
  params.set("hours", $("sessions-range").value);
  for (const [key, id] of [["node", "sessions-node"], ["class", "sessions-class"], ["state", "sessions-state"]]) {
    if ($(id).value) params.set(key, $(id).value);
  }
  const words = $("sessions-filter").value.trim();
  if (words) params.set("q", words);
  return params;
}

async function loadSessions() {
  $("sessions-count").textContent = "Loading…";
  try {
    const data = await api(`/api/sessions?${sessionsQuery()}`);
    if (!data.enabled) {
      $("sessions-count").textContent = "Connection history is off on this dashboard.";
      $("sessions-table").replaceChildren();
      $("sessions-credit").hidden = true;
      return;
    }
    renderSessions(data);
  } catch (error) {
    $("sessions-count").textContent = error.message;
  }
}

function renderSessions(data) {
  const rows = data.items;
  const shown = rows.length < data.total ? ` Showing the newest ${rows.length}; the CSV has them all.` : "";
  $("sessions-count").textContent =
    `${data.total} ${data.total === 1 ? "session" : "sessions"}.${shown} Sessions are kept for ${data.keep_days} days.`;
  const table = document.createElement("table");
  table.className = "heard sessions";
  const head = table.createTHead().insertRow();
  const labels = ["Connected", "Disconnected", "Length", "On", "Who", "Class", "Key-ups", "Talk"];
  if (data.private) labels.push("IP");
  const isp = Boolean(data.private && (data.isp || rows.some((row) => row.isp)));
  if (isp) labels.push("ISP");
  for (const label of labels) head.append(Object.assign(document.createElement("th"), { textContent: label }));
  const body = table.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    line.insertCell().textContent = whenLabel(row.connected);
    const ended = line.insertCell();
    ended.textContent = row.active ? "Active" : whenLabel(row.disconnected);
    line.insertCell().textContent = lengthLabel(row.seconds);
    line.insertCell().textContent = nodeName(row.node);
    const who = line.insertCell();
    const name = Object.assign(document.createElement("strong"), { textContent: row.remote });
    who.append(name, row.desc ? ` ${row.desc}` : "");
    line.insertCell().textContent = SESSION_CLASS_LABEL[row.class] || row.class;
    line.insertCell().textContent = row.keyups;
    line.insertCell().textContent = row.talk_seconds ? lengthLabel(row.talk_seconds) : "—";
    if (data.private) line.insertCell().textContent = row.ip || "—";
    if (isp) line.insertCell().textContent = row.isp || "—";
    // Times, lengths and node names read badly split over two lines; Who takes the slack.
    for (const index of [1, 2, 3, 7]) line.cells[index].style.whiteSpace = "nowrap";
  }
  $("sessions-table").replaceChildren(table);
  $("sessions-credit").hidden = !isp;
}

async function downloadSessions() {
  try {
    const response = await fetch(`${BASE}/api/sessions.csv?${sessionsQuery()}`, { credentials: "same-origin" });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || `request failed (${response.status})`);
    }
    const match = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = match ? match[1] : "sm-elite-connections.csv";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  } catch (error) {
    $("sessions-count").textContent = error.message;
  }
}
