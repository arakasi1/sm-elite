// Fork feature (repeater strip and hub cards). With node roles configured, hubs
// and repeaters leave the card list: each repeater gets a tile in the strip,
// each hub a card listing its repeaters, then its outside connections. A
// repeater keeps its full card only while the server says something about it is
// out of the ordinary (network_view "cards"). Nodes with no role keep their cards.
//
// Loaded before app.js, and uses app.js globals (state, $, nodeAttr, networkNode,
// nodeLabel, labelled, hubsText, compareNodes, clock, lengthLabel, ...) only when
// called. Tiles, hub cards and rows are built once and patched in place; the
// actions slots are left for a later feature. Repeaters' tiles and cards carry
// a health dot (healthDot) when the server sends their machine stats. Hub rows
// and Last heard carry each link's class (classTag), which the server decides.

const networkLive = { view: null, today: null };

const TX_REASON = { local: "Repeating", network: "Network", telemetry: "ID", playback: "Playback" };
const TX_REASON_TITLE = {
  local: "Repeating its own receiver",
  network: "Sending audio from the hub",
  telemetry: "Sending an ID or telemetry",
  playback: "Playing audio from a linked node",
};
// A conn's state and mode show only when they are not the usual ones.
const USUAL_STATE = "ESTABLISHED";
const USUAL_MODE = "Transceive";
const SINCE_JOINING = "Not since joining";
const CALLSIGN = /^(?:[A-Z]{1,2}|\d[A-Z]|[A-Z]\d)\d[A-Z]{1,4}$/i;
// Fork feature (link classes): the classes the server puts on links, by direction.
const LINK_CLASSES = {
  club: ["Club", "One of this site's own nodes"],
  partner: ["Partner", "A partner's hub or repeater"],
  linked: ["Linked", "An outside node this hub or repeater dialed out to"],
  member: ["Member", "Dialed in, and on a club hub's allowlist"],
  visitor: ["Visitor", "Dialed in, and not on an allowlist"],
};

function networkRole(id) {
  return networkNode(id)?.role || "";
}

// Called first by renderSnapshot: true when this snapshot is fully shown here.
function renderNetworkSnapshot(snap) {
  const role = networkRole(snap.node);
  if (!role) return false;
  $("network").hidden = false;
  if (role === "hub") {
    renderHubCard(snap);
    return true;
  }
  renderTile(snap);
  if (networkLive.view?.cards?.includes(String(snap.node))) return false;
  document.querySelector(`.card[data-node="${nodeAttr(snap.node)}"]`)?.remove();
  return true;
}

// The websocket's network and network_view messages: redraw every hub and repeater shown.
function onNetworkView(view) {
  networkLive.view = view;
  redrawNetwork();
}

function redrawNetwork() {
  for (const id of state.selected) {
    if (networkRole(id) && state.nodes.has(id)) renderSnapshot(state.nodes.get(id));
  }
}

function pruneNetwork() {
  for (const item of $("network").querySelectorAll("[data-repeater], [data-hub]")) {
    if (!state.selected.includes(item.dataset.repeater || item.dataset.hub)) item.remove();
  }
  $("network").hidden = !$("network").querySelector("[data-repeater], [data-hub]");
}

function insertInOrder(host, element, id, key) {
  const later = [...host.children].find((other) => compareNodes(id, other.dataset[key]) < 0);
  host.insertBefore(element, later || null);
}

// ---- Repeater tiles ----

function networkTile(id) {
  return $("strip").querySelector(`.tile[data-repeater="${nodeAttr(id)}"]`);
}

function tileFor(id) {
  let tile = networkTile(id);
  if (tile) return tile;
  tile = document.createElement("article");
  tile.className = "tile";
  tile.dataset.repeater = id;
  tile.innerHTML = `
    <header><div class="tile-title"><h3 class="tile-name"></h3><p class="tile-number"></p></div></header>
    <p class="tile-hubs"></p>
    <p class="lamps">
      <span class="lamp lamp-rx" title="Someone is keyed on its input">RX</span>
      <span class="lamp lamp-tx"><span>TX</span> <span class="reason"></span></span>
    </p>
    <div class="rx-meter" role="meter" aria-label="Receive level above the carrier" aria-valuemin="${RX_SCALE_LOW}" aria-valuemax="0" hidden>
      <span class="rx-track"><span class="rx-fill"></span><span class="rx-peak"></span></span>
      <span class="rx-read"></span><span class="rx-clip" hidden>CLIP</span>
    </div>
    <dl class="tile-counts" title="Today, since midnight" hidden>
      <dt title="Overs on its own receiver today: key-ups that aren't kerchunks">Overs</dt><dd data-figure="overs"></dd>
      <dt title="Very short key-ups on its own receiver today">Kerchunks</dt><dd data-figure="kerchunks"></dd>
      <dt title="How long its own receiver was keyed by RF today">Heard</dt><dd data-figure="heard"></dd>
      <dt title="How long its transmitter was keyed today for any reason: repeating, network audio, IDs. From app_rpt's own count, updated about once a minute">On air</dt><dd data-figure="on-air"></dd>
    </dl>
    <div class="tile-actions"></div>`;
  // The name and the number on lines of their own, so a long name never wraps away from its number.
  const named = Boolean(nodeLabel(id));
  tile.querySelector(".tile-name").replaceChildren(...labelled(id, id).filter((part) => !part.classList?.contains("sub")));
  tile.querySelector(".tile-number").textContent = named ? id : "";
  tile.querySelector("header").append(healthDot(id));
  fillTileVerbs(tile, id); // Fork feature (manager verbs): js/verbs.js
  insertInOrder($("strip"), tile, id, "repeater");
  paintTileCounts(tile);
  return tile;
}

function renderTile(snap) {
  const tile = tileFor(snap.node);
  tile.classList.toggle("offline", !snap.online);
  const hubs = tile.querySelector(".tile-hubs");
  const text = hubsText(snap.node);
  hubs.textContent = text || "Hub unknown";
  hubs.classList.toggle("none", text === HUB_NONE);
  if (!snap.online) hubs.textContent += ` · ${snap.error || "offline"}`;
  const rx = tile.querySelector(".lamp.lamp-rx");
  rx.classList.toggle("on", Boolean(snap.online && snap.rx_keyed));
  if (!rx.classList.contains("on")) clearRxLevel(tile, snap.node);
  const mode = snap.online ? (snap.tx || "idle") : "idle";
  const tx = tile.querySelector(".lamp.lamp-tx");
  tx.className = `lamp lamp-tx tx-${mode}`;
  tx.classList.toggle("on", mode !== "idle");
  tx.title = TX_REASON_TITLE[mode] || "Not transmitting";
  tx.querySelector(".reason").textContent = TX_REASON[mode] || "";
}

// ---- RX level meter (arakasi1/sm-elite#36) ----

// The bar starts at the key-up's carrier floor (its quietest frame: CTCSS tone and noise) and runs to 0 dBFS,
// so voice shows as its rise above the carrier rather than a few dB on a fixed scale. The bottom is kept
// between RX_SCALE_LOW and RX_SCALE_HIGH, so a quiet input or a hot carrier still leaves a usable bar, and
// RX_SCALE_LOW stands in until the floor is known. The reading is measured from the same bottom.
// The ASL USB-interface targets: average ≤ −12, peak ≤ −3, no clips. The shade marks the peak target, so the
// tick (the held peak) in the shade means amber.
const RX_SCALE_LOW = -60;
const RX_SCALE_HIGH = -18;
const RX_AVG_TARGET = -12;
const RX_PEAK_TARGET = -3;
const RX_PEAK_HOLD_MS = 1500;
const RX_CLIP_HOLD_MS = 2000;
// Per repeater: the held peak and when it was set, and when it last clipped.
const rxHeld = new Map();

function rxPercent(db, bottom) {
  return Math.max(0, Math.min(100, ((db - bottom) / -bottom) * 100));
}

function dbText(db, digits = 0) {
  return db.toFixed(digits).replace(/^-/, "\u2212");
}

// The websocket's rx_level message: a reading while RX is keyed, or null when it ends.
function onRxLevel(id, level) {
  const tile = networkTile(id);
  if (!tile) return;
  if (!level) {
    clearRxLevel(tile, id);
    return;
  }
  const now = performance.now();
  const held = rxHeld.get(id) || { peak: -Infinity, peakAt: 0, clipAt: -Infinity };
  if (level.peak >= held.peak || now - held.peakAt > RX_PEAK_HOLD_MS) {
    held.peak = level.peak;
    held.peakAt = now;
  }
  if (level.clips > 0) held.clipAt = now;
  rxHeld.set(id, held);
  const clipping = now - held.clipAt < RX_CLIP_HOLD_MS;
  const floor = Number.isFinite(level.floor) ? level.floor : RX_SCALE_LOW;
  const bottom = Math.max(RX_SCALE_LOW, Math.min(RX_SCALE_HIGH, floor));
  const loudest = Math.max(bottom, level.max);
  const above = Math.round(loudest - bottom);
  const meter = tile.querySelector(".rx-meter");
  meter.hidden = false;
  meter.classList.toggle("hot", level.avg > RX_AVG_TARGET || held.peak > RX_PEAK_TARGET);
  meter.classList.toggle("clipping", clipping);
  meter.style.setProperty("--rx-target", `${rxPercent(RX_PEAK_TARGET, bottom)}%`);
  meter.style.setProperty("--rx-level", `${rxPercent(loudest, bottom)}%`);
  meter.style.setProperty("--rx-peak", `${rxPercent(held.peak, bottom)}%`);
  meter.setAttribute("aria-valuemin", String(Math.round(bottom)));
  meter.setAttribute("aria-valuenow", String(Math.round(loudest)));
  meter.setAttribute("aria-valuetext", `${above} dB above the carrier, peak ${dbText(held.peak, 1)} dBFS${clipping ? ", clipping" : ""}`);
  const carrier = Number.isFinite(level.floor) ? `carrier ${dbText(level.floor)} dBFS` : "carrier not measured yet";
  meter.title = `${above} dB above the bar's start (${dbText(bottom)} dBFS): loudest 20 ms ${dbText(level.max)} dBFS, ${carrier}\n`
    + `Average ${dbText(level.avg)} dBFS · peak ${dbText(level.peak, 1)} dBFS · ${level.clips} clipped samples in the last second\n`
    + `Targets: average ${dbText(RX_AVG_TARGET)}, peak ${dbText(RX_PEAK_TARGET)} dBFS or lower, no clips`;
  meter.querySelector(".rx-read").textContent = `+${above} dB`;
  meter.querySelector(".rx-clip").hidden = !clipping;
}

function clearRxLevel(tile, id) {
  rxHeld.delete(String(id));
  const meter = tile.querySelector(".rx-meter");
  if (meter) meter.hidden = true;
}

// ---- Health dot (arakasi1/sm-elite#49) ----

// The websocket's repeater_health message: a repeater's own machine stats with the header pill's levels, or null
// when it publishes none. The server sends it only to pages that may see the pill's figures, so a page without
// them never draws a dot. Hover the dot for the figures; click or tap it to open them.
const repeaterHealth = new Map();
const HEALTH_DOT_WORDS = { ok: "normal", warn: "high", crit: "very high" };

function onRepeaterHealth(id, health) {
  if (health) repeaterHealth.set(String(id), health);
  else repeaterHealth.delete(String(id));
  for (const menu of document.querySelectorAll(`.health-dot-menu[data-node="${nodeAttr(id)}"]`)) paintHealthDot(menu);
}

// A new socket replays only the dots that are set, so one cleared while it was down must go first.
function resetRepeaterHealth() {
  repeaterHealth.clear();
  repaintHealthDots();
}

// Every dot again, as after the Display setting for °F or °C changes.
function repaintHealthDots() {
  for (const menu of document.querySelectorAll(".health-dot-menu")) paintHealthDot(menu);
}

function healthDot(id) {
  const menu = document.createElement("details");
  menu.className = "menu health-dot-menu";
  menu.dataset.node = id;
  menu.innerHTML = `<summary class="health-dot"></summary><div class="menu-panel health-detail"></div>`;
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    // The panel hangs left from the dot; near the left edge (a phone's first column) slide it back on screen.
    const panel = menu.querySelector(".menu-panel");
    panel.style.right = "";
    const left = panel.getBoundingClientRect().left;
    if (left < 8) panel.style.right = `${left - 8}px`;
  });
  paintHealthDot(menu);
  return menu;
}

function healthDotRows(health) {
  const levels = health.levels || {};
  const rows = [];
  const add = (label, value, level) => rows.push({ label, value, level: level || "ok" });
  if (health.temp_c !== undefined) add("CPU temperature", healthTempLabel(health.temp_c), levels.temp);
  if (health.load) add("Load", `${health.load.join(" · ")} (${plural(health.cores || 1, "core")})`, levels.load);
  if (health.disk_pct !== undefined) add("Disk", `${health.disk_pct}% used`, levels.disk);
  if (health.uptime) add("Uptime", health.uptime);
  return rows;
}

function paintHealthDot(menu) {
  const health = repeaterHealth.get(menu.dataset.node);
  menu.hidden = !health;
  if (!health) {
    menu.open = false;
    return;
  }
  const level = health.levels?.level || "ok";
  const rows = healthDotRows(health);
  const dot = menu.querySelector(".health-dot");
  dot.className = `health-dot ${level}`;
  dot.setAttribute("aria-label", `Machine health ${HEALTH_DOT_WORDS[level] || "normal"}`);
  dot.title = ["Machine stats this node publishes",
    ...rows.map((row) => `${row.label}: ${row.value}${HEALTH_WORDS[row.level] ? ` (${HEALTH_WORDS[row.level]})` : ""}`)].join("\n");
  const list = document.createElement("dl");
  for (const row of rows) {
    const term = document.createElement("dt");
    term.textContent = row.label;
    const value = document.createElement("dd");
    value.className = row.level;
    value.textContent = HEALTH_WORDS[row.level] ? `${row.value} · ${HEALTH_WORDS[row.level]}` : row.value;
    list.append(term, value);
  }
  const note = document.createElement("p");
  note.className = "muted small";
  note.textContent = "Machine stats this node publishes";
  menu.querySelector(".menu-panel").replaceChildren(list, note);
}

// ---- Hub cards ----

function hubCard(id) {
  return $("hub-cards").querySelector(`.hub-card[data-hub="${nodeAttr(id)}"]`);
}

function hubCardFor(id) {
  let card = hubCard(id);
  if (card) return card;
  card = document.createElement("article");
  card.className = "panel hub-card";
  card.dataset.hub = id;
  card.innerHTML = `
    <header><h2 class="hub-name"></h2><span class="hub-meta muted"></span><span class="hub-actions"></span></header>
    <p class="on-air"></p>
    <p class="hub-counts" hidden></p>
    <table class="hub-conns">
      <thead><tr><th>Node</th><th>Connected</th><th>Last talked</th><th class="row-actions"></th></tr></thead>
      <tbody class="ours"></tbody>
      <tbody class="outside"></tbody>
    </table>`;
  card.querySelector(".hub-name").replaceChildren(...labelled(id, id));
  fillHubVerbs(card, id); // Fork feature (manager verbs): js/verbs.js
  fillHubMenu(card, id); // Fork feature (Advanced drawer): js/advanced.js
  insertInOrder($("hub-cards"), card, id, "hub");
  paintHubCounts(card);
  return card;
}

function renderHubCard(snap) {
  const card = hubCardFor(snap.node);
  const conns = snap.online ? snap.conns || [] : [];
  card.classList.toggle("hub-empty", !conns.length);
  card.querySelector(".hub-meta").textContent = !snap.online
    ? snap.error || "offline"
    : conns.length ? `${conns.length} connected` : "No connections";
  renderOnAir(card.querySelector(".on-air"), networkLive.view?.on_air?.[snap.node] || []);
  const seen = new Set();
  for (const conn of conns) {
    const id = String(conn.node);
    seen.add(id);
    renderHubRow(card, snap.node, conn);
  }
  for (const row of card.querySelectorAll("tbody tr")) {
    if (!seen.has(row.dataset.node)) row.remove();
  }
}

function renderOnAir(line, origins) {
  line.classList.toggle("live", origins.length > 0);
  line.textContent = origins.length ? `On the air: ${origins.map(originName).join(", ")}` : "Quiet";
}

function originName(origin) {
  if (origin.kind === "rf") return `${nodeLabel(origin.node) || origin.node} RF`;
  return nodeLabel(origin.node) || outsideName(origin.node, origin.desc).join(" ");
}

// An app user is a callsign with an "app" tag; a node is its number and its callsign when the description has one.
function outsideName(id, desc) {
  if (!/^\d+$/.test(id)) return [id, "app"];
  const call = String(desc || "").split(/\s+/)[0];
  return CALLSIGN.test(call) ? [id, call] : [id];
}

// Fork feature (stats links): small links from a node number to AllStarLink's stats page and
// bubble chart of the whole linked tree. Plain links, so the dashboard fetches nothing. Only a
// numeric id is an AllStar node; an app user's callsign has no stats page, so it gets no links.
const STATS_BASE = "https://stats.allstarlink.org/stats/";

function statsLinks(id) {
  const text = String(id);
  if (!/^\d+$/.test(text)) return [];
  const make = (label, path, title) => {
    const link = document.createElement("a");
    link.className = "stats-link";
    link.href = `${STATS_BASE}${text}${path}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = label;
    link.title = title;
    // The row or cell underneath puts the node in Target on a click; a link only opens its page.
    link.addEventListener("click", (event) => event.stopPropagation());
    link.addEventListener("dblclick", (event) => event.stopPropagation());
    return link;
  };
  const box = document.createElement("span");
  box.className = "stats-links";
  box.append(
    make("stats", "", `AllStarLink's page for node ${text}, with its live connections`),
    " ",
    make("map", "/networkMap", `AllStarLink's bubble chart of everything linked to node ${text}`),
  );
  return [" ", box];
}

function renderHubRow(card, hub, conn) {
  const id = String(conn.node);
  const kind = networkRole(id) || "outside";
  let row = card.querySelector(`tbody tr[data-node="${nodeAttr(id)}"]`);
  if (row && row.dataset.kind !== kind) {
    row.remove();
    row = null;
  }
  if (!row) {
    row = document.createElement("tr");
    row.dataset.node = id;
    row.dataset.kind = kind;
    row.innerHTML = "<td class='who'></td><td class='for'></td><td class='talked'></td><td class='row-actions'></td>";
    row.title = "Click to put this node in Target";
    row.addEventListener("click", (event) => {
      if (event.target.closest(".row-actions")) return;
      if (operator()) setLocalNode(hub);
      chooseTarget(id);
    });
    fillRowVerbs(card, row, hub, id); // Fork feature (manager verbs): js/verbs.js
    if (kind === "outside") {
      card.querySelector("tbody.outside").append(row);
    } else {
      // Repeaters first, then any of our hubs linked in, each in config order.
      const ours = card.querySelector("tbody.ours");
      const rank = (item) => (item.dataset.kind === "repeater" ? 0 : 1);
      const later = [...ours.children].find((other) => rank(row) - rank(other) < 0
        || (rank(row) === rank(other) && compareNodes(id, other.dataset.node) < 0));
      ours.insertBefore(row, later || null);
    }
  }
  const who = row.querySelector(".who");
  if (kind === "outside") {
    const [name, extra] = outsideName(id, "");
    const parts = [name];
    if (extra === "app") {
      parts.push(" ", tag("app", "app-tag"));
    } else if (conn.desc) {
      parts.push(` · ${conn.desc}`);
    }
    who.replaceChildren(...pickTarget(...parts), ...statsLinks(id)); // Fork feature (stats links); fix (keyboard targets)
  } else {
    who.replaceChildren(...pickTarget(...labelled(id, id)), ...statsLinks(id)); // Fork feature (stats links); fix (keyboard targets)
  }
  const unusual = [conn.state, conn.mode]
    .filter((value) => value && value !== USUAL_STATE && value !== USUAL_MODE)
    .map((value) => value.toLowerCase());
  for (const value of new Set(unusual)) who.append(" ", tag(value, "conn-note"));
  const badge = classTag(conn.class);
  if (badge) who.append(" ", badge);
  row.querySelector(".for").textContent = connectedFor(conn.elapsed);
  // Fork feature (not since joining): when a quiet link's node last talked on this hub, from Last heard.
  const before = conn.ptt ? null : networkLive.view?.last_over?.[hub]?.[id];
  const talked = row.querySelector(".talked");
  talked.textContent = conn.ptt ? "Talking" : lastTalked(conn.since_unkey, before);
  if (talked.textContent === SINCE_JOINING) {
    talked.title = `Last talked here ${agoLabel(before)}, before this link joined`;
  } else {
    talked.removeAttribute("title");
  }
  row.classList.toggle("keyed", Boolean(conn.ptt));
  row.classList.toggle("connecting", String(conn.state || "").toUpperCase() === "CONNECTING");
  row.classList.toggle("selected", id === state.target);
}

// ---- Today's counters (fork feature: daily totals) ----

// The websocket's today message: {day, qso_quiet_seconds, net_minutes, nodes: {id: {keyups, kerchunks, talk_seconds, ...}}}.
function onToday(today) {
  networkLive.today = today;
  for (const tile of $("strip").querySelectorAll(".tile")) paintTileCounts(tile);
  for (const card of $("hub-cards").querySelectorAll(".hub-card")) paintHubCounts(card);
}

function todayFor(id) {
  return networkLive.today?.nodes?.[String(id)] || null;
}

// One figure per line: Heard is its receiver's talk time, On air its transmitter's air time (tx_seconds).
function paintTileCounts(tile) {
  const counts = todayFor(tile.dataset.repeater);
  const figures = tile.querySelector(".tile-counts");
  figures.hidden = !counts;
  if (!counts) return;
  const show = (name, text) => { figures.querySelector(`[data-figure="${name}"]`).textContent = text; };
  show("overs", String(overs(counts.keyups, counts.kerchunks)));
  show("kerchunks", String(Number(counts.kerchunks) || 0));
  show("heard", talkClock(counts.talk_seconds));
  show("on-air", talkClock(counts.tx_seconds));
}

function paintHubCounts(card) {
  const counts = todayFor(card.dataset.hub);
  const line = card.querySelector(".hub-counts");
  line.hidden = !counts || counts.transmissions === undefined;
  if (line.hidden) return;
  const heard = overs(counts.transmissions, counts.transmission_kerchunks);
  // Fork feature (nets): long QSOs count apart, as nets, shown once there is one.
  const nets = Number(counts.nets) || 0;
  const netPart = nets ? ` · ${plural(nets, "net")}` : "";
  line.textContent = `Today ${plural(counts.qsos, "QSO")}${netPart} · ${plural(heard, "over")} · ${talkClock(counts.transmission_seconds)} talk`;
  line.title = `Since midnight: QSOs, the overs this hub heard directly, and how long its transmissions lasted. ${qsoNote(networkLive.today.qso_quiet_seconds)}. ${netNote(networkLive.today.net_minutes)}.`;
}

// Overs are the key-ups that aren't kerchunks: a repeater's receiver key-ups less its kerchunks, or a hub's
// transmissions heard directly less the kerchunks among them.
function overs(keyups, kerchunks) {
  return (Number(keyups) || 0) - (Number(kerchunks) || 0);
}

// What a QSO is, with the site's quiet (the server sends it wherever there are hubs).
function qsoNote(quiet) {
  const seconds = Math.round(Number(quiet));
  const span = seconds % 60 ? plural(seconds, "second") : plural(seconds / 60, "minute");
  return `A QSO is a stretch of traffic between ${span} of quiet, holding at least two overs`;
}

// Fork feature (nets): what a net is, with the site's net_minutes (sent wherever there are hubs).
function netNote(minutes) {
  const value = Number(minutes);
  const span = value >= 1 && Number.isInteger(value) ? plural(value, "minute") : plural(Math.round(value * 60), "second");
  return `A QSO lasting ${span} or more is a net, counted apart from the QSOs`;
}

function plural(count, noun) {
  const value = Number(count) || 0;
  return `${value} ${noun}${value === 1 ? "" : "s"}`;
}

// Talk time as a clock: 6:12, or 1:06:12 past an hour.
function talkClock(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = String(total % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

function tag(text, className) {
  const span = document.createElement("span");
  span.className = className;
  span.textContent = text;
  return span;
}

// A link's class as a small tag, or null for a link with none (a site without roles, a link still connecting).
function classTag(name) {
  const known = LINK_CLASSES[name];
  if (!known) return null;
  const badge = tag(known[0], `class-tag class-${name}`);
  badge.title = known[1];
  return badge;
}

function connectedFor(elapsed) {
  const parts = String(elapsed || "").split(":").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return elapsed || "";
  return lengthLabel(parts[0] * 3600 + parts[1] * 60 + parts[2]);
}

// A link's timers start when it joins: with no over since, "Never" only when this hub has no over from it on record.
function lastTalked(seconds, before) {
  if (seconds === null || seconds === undefined || Number(seconds) < 0) return before ? SINCE_JOINING : "Never";
  return `${lengthLabel(seconds)} ago`;
}
