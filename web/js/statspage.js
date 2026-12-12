// Fork feature (stats page). A Stats button in the header opens a day, week,
// month or year of the daily totals: per repeater overs (kerchunks stacked),
// talk time, air time and the QSOs and nets it took part in; per hub QSOs and
// their lengths, nets, overs, talk time, sessions by class and the busiest
// outside talkers. "Compare" sets each figure beside the same
// stretch of the period before. On for sites with node roles, or with
// [history] stats_page = yes; the button stays hidden otherwise.
//
// Everything comes from GET /api/stats, which never carries an address. Charts
// are plain HTML bars sized with element.style, so there is nothing to load.
// Loaded before app.js; uses its globals (state, $, api, nodeName, lengthLabel)
// only when called. Names start with statsPage: app.js already has paintStats
// and state.stats for the favorites activity scan.

const STATS_PAGE_PERIODS = [["day", "Day"], ["week", "Week"], ["month", "Month"], ["year", "Year"]];
const STATS_PAGE_NOUN = { day: "day", week: "week", month: "month", year: "year" };
const STATS_PAGE_CLASSES = [
  ["club", "Club"], ["partner", "Partner"], ["linked", "Linked"], ["member", "Member"], ["visitor", "Visitor"],
];
const STATS_PAGE_COMPARE = "smelite-stats-compare";

// Fork feature (link classes): only hubs and repeaters dial Linked nodes, so a site without roles shows no Linked.
function statsPageClassList() {
  return STATS_PAGE_CLASSES.filter(([key]) => key !== "linked" || state.boot?.network);
}

const statsPageView = { period: "week", day: "", data: null };

function wireStatsPage() {
  const button = $("stats-btn");
  if (!button || !state.boot?.stats_page) return;
  button.hidden = false;
  button.addEventListener("click", openStatsPage);
}

function statsPageEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function statsPageDialog() {
  let dialog = $("stats-dialog");
  if (dialog) return dialog;
  dialog = statsPageEl("dialog", "wider stats-page");
  dialog.id = "stats-dialog";
  dialog.setAttribute("aria-labelledby", "stats-title");
  const title = statsPageEl("h2", "", "Stats");
  title.id = "stats-title";
  const tabs = statsPageEl("div", "tabs stats-periods");
  tabs.setAttribute("role", "group");
  tabs.setAttribute("aria-label", "Period");
  for (const [value, label] of STATS_PAGE_PERIODS) {
    const button = statsPageEl("button", "", label);
    button.type = "button";
    button.dataset.period = value;
    button.addEventListener("click", () => {
      statsPageView.period = value;
      loadStatsPage();
    });
    tabs.append(button);
  }
  const nav = statsPageEl("div", "stats-nav");
  const back = statsPageEl("button", "ghost", "‹");
  back.type = "button";
  back.id = "stats-back";
  const ahead = statsPageEl("button", "ghost", "›");
  ahead.type = "button";
  ahead.id = "stats-ahead";
  back.addEventListener("click", () => statsPageStep(-1));
  ahead.addEventListener("click", () => statsPageStep(1));
  const heading = statsPageEl("h3", "stats-heading");
  heading.id = "stats-heading";
  heading.setAttribute("aria-live", "polite");
  nav.append(back, heading, ahead);
  const compare = statsPageEl("label", "check stats-compare");
  const box = Object.assign(document.createElement("input"), { type: "checkbox", id: "stats-compare" });
  box.checked = localStorage.getItem(STATS_PAGE_COMPARE) !== "no";
  box.addEventListener("change", () => {
    localStorage.setItem(STATS_PAGE_COMPARE, box.checked ? "yes" : "no");
    if (statsPageView.data) renderStatsPage(statsPageView.data);
  });
  compare.append(box, " Compare with the previous period");
  const note = statsPageEl("p", "hint");
  note.id = "stats-note";
  const body = statsPageEl("div", "stats-body");
  body.id = "stats-body";
  dialog.append(title, tabs, nav, compare, note, body);
  document.body.append(dialog);
  popup(dialog); // Fork feature (popup close)
  return dialog;
}

function openStatsPage() {
  statsPageDialog().showModal();
  loadStatsPage();
}

// ISO days are calendar days in the site's zone; read and write them as UTC dates so the browser's zone can't shift them.
function statsPageDate(day) {
  return new Date(`${day}T00:00:00Z`);
}

function statsPageIso(date) {
  return date.toISOString().slice(0, 10);
}

function statsPageFormat(day, options) {
  return statsPageDate(day).toLocaleDateString([], { timeZone: "UTC", ...options });
}

// A day in the period before or after the one shown.
function statsPageStep(direction) {
  const data = statsPageView.data;
  if (!data?.enabled) return;
  const date = statsPageDate(direction < 0 ? data.start : data.end);
  date.setUTCDate(date.getUTCDate() + direction);
  statsPageView.day = statsPageIso(date) > data.today ? "" : statsPageIso(date);
  loadStatsPage();
}

async function loadStatsPage() {
  for (const button of document.querySelectorAll("#stats-dialog .stats-periods button")) {
    button.classList.toggle("on", button.dataset.period === statsPageView.period);
    button.setAttribute("aria-pressed", String(button.dataset.period === statsPageView.period));
  }
  $("stats-note").textContent = "Loading…";
  const params = new URLSearchParams({ period: statsPageView.period });
  if (statsPageView.day) params.set("day", statsPageView.day);
  try {
    const data = await api(`/api/stats?${params}`);
    statsPageView.data = data;
    statsPageDerive(data);
    if (!data.enabled) {
      $("stats-heading").textContent = "";
      $("stats-note").textContent = "Stats are off on this dashboard: they need Last heard.";
      $("stats-body").replaceChildren();
      return;
    }
    renderStatsPage(data);
  } catch (error) {
    $("stats-note").textContent = error.message;
  }
}

function statsPageTitle(data) {
  const { period, start, end } = data;
  if (period === "day") return statsPageFormat(start, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  if (period === "week") {
    const from = statsPageFormat(start, { day: "numeric", month: "short" });
    return `Week of ${from} – ${statsPageFormat(end, { day: "numeric", month: "short", year: "numeric" })}`;
  }
  if (period === "month") return statsPageFormat(start, { month: "long", year: "numeric" });
  return start.slice(0, 4);
}

function statsPageSpan(range) {
  const from = statsPageFormat(range.from, { day: "numeric", month: "short" });
  if (range.from === range.to) return statsPageFormat(range.from, { day: "numeric", month: "short", year: "numeric" });
  return `${from} – ${statsPageFormat(range.to, { day: "numeric", month: "short", year: "numeric" })}`;
}

function statsPageCompare() {
  return $("stats-compare")?.checked;
}

function renderStatsPage(data) {
  $("stats-heading").textContent = statsPageTitle(data);
  $("stats-back").title = `Previous ${STATS_PAGE_NOUN[data.period]}`;
  $("stats-back").setAttribute("aria-label", `Previous ${STATS_PAGE_NOUN[data.period]}`);
  $("stats-ahead").title = `Next ${STATS_PAGE_NOUN[data.period]}`;
  $("stats-ahead").setAttribute("aria-label", `Next ${STATS_PAGE_NOUN[data.period]}`);
  $("stats-ahead").disabled = data.end >= data.today;
  const running = data.current.to < data.end ? ` So far: ${statsPageSpan(data.current)}.` : "";
  const versus = statsPageCompare() ? ` Compared with ${statsPageSpan(data.previous)}.` : "";
  $("stats-note").textContent = `Days run midnight to midnight, ${data.timezone || "server time"}.${running}${versus}`;
  const ids = (state.boot.nodes || []).map((node) => node.id).filter((id) => id in data.current.total);
  const roleOf = (id) => (state.boot.network ? networkNode(id)?.role || "" : "");
  const hubs = ids.filter((id) => roleOf(id) === "hub");
  const repeaters = ids.filter((id) => roleOf(id) === "repeater");
  const others = ids.filter((id) => !roleOf(id));
  const parts = [];
  if (repeaters.length) parts.push(statsPageNodes("Repeaters", repeaters, data));
  if (hubs.length) parts.push(statsPageHubs(hubs, data));
  if (others.length) parts.push(statsPageNodes(state.boot.network ? "Other nodes" : "Nodes", others, data));
  if (!state.boot.network) parts.push(statsPageTalkerSection(others, data));
  $("stats-body").replaceChildren(...parts);
}

// --- figures and comparisons -------------------------------------------------

// Figures the page works out from the totals: a hub's overs (its transmissions less the kerchunks among
// them) and its average QSO.
function statsPageDerive(data) {
  for (const range of [data.current, data.previous]) {
    for (const nodes of [range?.total, ...(range?.periods || []).map((period) => period.nodes)]) {
      for (const totals of Object.values(nodes || {})) {
        if (totals.transmissions === undefined) continue;
        totals.overs = overs(totals.transmissions, totals.transmission_kerchunks);
        totals.qso_average_seconds = totals.qsos ? (Number(totals.qso_seconds) || 0) / totals.qsos : 0;
      }
    }
  }
}

function statsPageCount(value) {
  return Math.round(Number(value) || 0).toLocaleString();
}

function statsPageValue(metric, value) {
  return /seconds$/.test(metric) ? lengthLabel(value) : statsPageCount(value);
}

function statsPageDelta(now, before) {
  now = Number(now) || 0;
  before = Number(before) || 0;
  if (!before) return now ? "new" : "no change";
  const change = Math.round(((now - before) / before) * 100);
  return change === 0 ? "no change" : `${change > 0 ? "+" : "−"}${Math.abs(change)}%`;
}

// A row of headline figures for one node: each value, and with Compare, the period before and the change.
function statsPageFigures(id, metrics, data) {
  const list = statsPageEl("dl", "stats-figures");
  const now = data.current.total[id] || {};
  const before = data.previous.total[id] || {};
  for (const [metric, label, help] of metrics) {
    const item = statsPageEl("div", "stats-figure");
    if (help) item.title = help;
    item.append(statsPageEl("dt", "", label), statsPageEl("dd", "", statsPageValue(metric, now[metric])));
    if (statsPageCompare()) {
      const delta = statsPageDelta(now[metric], before[metric]);
      const line = statsPageEl("dd", "stats-was", `was ${statsPageValue(metric, before[metric])} · ${delta}`);
      list.dataset.compare = "yes";
      item.append(line);
    }
    list.append(item);
  }
  return list;
}

// --- bars across nodes -------------------------------------------------------

// One horizontal bar per node, on one scale. ``parts`` gives [value, className] segments; with Compare a
// tick marks the previous period's total. ``text``, when given, words a node's totals for the value column.
function statsPageRows(title, ids, data, value, parts, format, text = null) {
  const figure = statsPageEl("figure", "stats-chart");
  figure.append(statsPageEl("figcaption", "", title));
  const now = ids.map((id) => value(data.current.total[id] || {}));
  const before = ids.map((id) => value(data.previous.total[id] || {}));
  const compare = statsPageCompare();
  const top = Math.max(1, ...now, ...(compare ? before : []));
  ids.forEach((id, index) => {
    const row = statsPageEl("div", "stats-row");
    const name = statsPageEl("span", "stats-row-name", nodeName(id));
    const track = statsPageEl("span", "stats-track");
    for (const [amount, className] of parts(data.current.total[id] || {})) {
      if (!amount) continue;
      const bar = statsPageEl("span", `stats-bar ${className}`);
      bar.style.width = `${(amount / top) * 100}%`;
      track.append(bar);
    }
    // A tick on the baseline would only be noise.
    if (compare && before[index]) {
      const tick = statsPageEl("span", "stats-tick");
      tick.style.left = `${(before[index] / top) * 100}%`;
      tick.title = `Previous period: ${format(before[index])}`;
      track.prepend(tick);
    }
    const shown = text ? text(data.current.total[id] || {}) : format(now[index]);
    const was = text ? text(data.previous.total[id] || {}) : format(before[index]);
    row.append(name, track, statsPageEl("span", "stats-row-value", compare ? `${shown} (was ${was})` : shown));
    figure.append(row);
  });
  return figure;
}

function statsPageLegend(items) {
  const legend = statsPageEl("p", "stats-legend");
  for (const [label, className] of items) {
    const key = statsPageEl("span", "stats-key");
    key.append(statsPageEl("span", `stats-swatch ${className}`), label);
    legend.append(key);
  }
  return legend;
}

// --- bars over time ----------------------------------------------------------

// Every bar of the whole period (days, or months for a year), so the axis doesn't shift as the period fills.
function statsPageBuckets(data) {
  const found = [];
  const cursor = statsPageDate(data.start);
  while (statsPageIso(cursor) <= data.end) {
    found.push(statsPageIso(cursor));
    if (data.by === "month") cursor.setUTCMonth(cursor.getUTCMonth() + 1);
    else cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return found;
}

function statsPageTickLabel(day, data, index, count) {
  if (data.by === "month") return statsPageFormat(day, { month: "narrow" });
  if (data.period === "week") return statsPageFormat(day, { weekday: "short" });
  const number = Number(day.slice(8));
  // The 1st, every 5th and the last day; a 5th too close to the last would run into it.
  const fifth = number % 5 === 0 && count - number >= 3;
  return number === 1 || fifth || index === count - 1 ? String(number) : "";
}

function statsPageBucketLabel(day, data) {
  if (data.by === "month") return statsPageFormat(day, { month: "long", year: "numeric" });
  return statsPageFormat(day, { weekday: "short", day: "numeric", month: "short" });
}

// Columns of one node's ``metric`` through the period; ``stacked`` is drawn as the lower part of each column.
// ``top`` is shared by the charts beside it so they read on one scale.
function statsPageColumns(title, id, data, metric, stacked, noun, top) {
  const buckets = statsPageBuckets(data);
  const now = new Map(data.current.periods.map((period) => [period.start, period.nodes[id] || {}]));
  const before = data.previous.periods.map((period) => period.nodes[id] || {});
  const compare = statsPageCompare();
  const figure = statsPageEl("figure", "stats-chart stats-time");
  figure.append(statsPageEl("figcaption", "", title));
  const plot = statsPageEl("div", "stats-cols");
  plot.setAttribute("role", "img");
  let total = 0;
  let totalLower = 0;
  buckets.forEach((day, index) => {
    const values = now.get(day);
    const column = statsPageEl("div", "stats-col");
    const label = statsPageBucketLabel(day, data);
    if (values) {
      const amount = Number(values[metric]) || 0;
      const lower = stacked ? Math.min(amount, Number(values[stacked[0]]) || 0) : 0;
      total += amount;
      totalLower += lower;
      // The column runs bottom up (column-reverse): the stacked part first, at the foot.
      if (lower) {
        const bar = statsPageEl("span", "stats-bar stats-part");
        bar.style.height = `${(lower / top) * 100}%`;
        column.append(bar);
      }
      if (amount - lower) {
        const bar = statsPageEl("span", "stats-bar stats-main");
        bar.style.height = `${((amount - lower) / top) * 100}%`;
        column.append(bar);
      }
      column.title = `${label}: ${amount - lower} ${noun}${stacked ? `, ${lower} ${stacked[1]}` : ""}`;
    } else {
      column.classList.add("stats-future");
      column.title = `${label}: not yet`;
    }
    if (compare && before[index]) {
      const was = Number(before[index][metric]) || 0;
      if (was) {
        const tick = statsPageEl("span", "stats-tick");
        tick.style.bottom = `${(was / top) * 100}%`;
        column.prepend(tick);
      }
      const wasLower = stacked ? Math.min(was, Number(before[index][stacked[0]]) || 0) : 0;
      column.title += ` (previous period: ${was - wasLower}${stacked ? ` ${noun}, ${wasLower} ${stacked[1]}` : ""})`;
    }
    plot.append(column);
  });
  plot.setAttribute("aria-label", `${title}: ${total - totalLower} ${noun}${stacked ? `, ${totalLower} ${stacked[1]}` : ""} in all`);
  const axis = statsPageEl("div", "stats-axis");
  buckets.forEach((day, index) => axis.append(statsPageEl("span", "", statsPageTickLabel(day, data, index, buckets.length))));
  const scale = statsPageEl("span", "stats-scale", statsPageCount(top));
  figure.append(scale, plot, axis);
  return figure;
}

// The tallest column across ``ids`` (and the previous period's with Compare), shared by their charts.
function statsPageTop(ids, data, metric) {
  const values = [];
  for (const range of statsPageCompare() ? [data.current, data.previous] : [data.current]) {
    for (const period of range.periods) for (const id of ids) values.push(Number(period.nodes[id]?.[metric]) || 0);
  }
  return Math.max(1, ...values);
}

// --- sections ----------------------------------------------------------------

function statsPageSection(title) {
  const section = statsPageEl("section", "stats-section");
  section.append(statsPageEl("h3", "", title));
  return section;
}

// Overs and kerchunks on a node's own receiver, worded for the value column.
function statsPageOvers(totals) {
  return `${statsPageCount(overs(totals.keyups, totals.kerchunks))} · ${statsPageCount(totals.kerchunks)}`;
}

function statsPageNodes(title, ids, data) {
  const section = statsPageSection(title);
  const kerchunk = [["Overs", "stats-main"], ["Kerchunks", "stats-part"]];
  // QSOs need hubs: only repeaters on a site with roles have them.
  const inQsos = ids.filter((id) => data.current.total[id]?.qsos !== undefined);
  section.append(
    statsPageLegend(kerchunk),
    statsPageRows("Overs · kerchunks (receiver keyed by RF)", ids, data, (totals) => totals.keyups || 0,
      (totals) => [[totals.kerchunks || 0, "stats-part"], [overs(totals.keyups, totals.kerchunks), "stats-main"]],
      statsPageCount, statsPageOvers),
    statsPageRows("Talk time (receiver keyed by RF)", ids, data, (totals) => totals.talk_seconds || 0,
      (totals) => [[totals.talk_seconds || 0, "stats-main"]], lengthLabel),
    statsPageRows("Air time (transmitter on, network audio and IDs included)", ids, data, (totals) => totals.tx_seconds || 0,
      (totals) => [[totals.tx_seconds || 0, "stats-main"]], lengthLabel),
  );
  if (inQsos.length) {
    section.append(statsPageRows("QSOs taken part in (an over on its receiver)", inQsos, data, (totals) => totals.qsos || 0,
      (totals) => [[totals.qsos || 0, "stats-main"]], statsPageCount));
    // Fork feature (nets).
    section.append(statsPageRows("Nets taken part in (an over on its receiver)", inQsos, data, (totals) => totals.nets || 0,
      (totals) => [[totals.nets || 0, "stats-main"]], statsPageCount));
  }
  if (data.period === "day") return section;
  const top = statsPageTop(ids, data, "keyups");
  const unit = data.by === "month" ? "month" : "day";
  const grid = statsPageEl("div", "stats-grid");
  for (const id of ids) {
    grid.append(statsPageColumns(`${nodeName(id)}: overs by ${unit}`, id, data, "keyups", ["kerchunks", "kerchunks"], "overs", top));
  }
  section.append(grid);
  return section;
}

function statsPageHubs(hubs, data) {
  const section = statsPageSection("Hubs");
  const sessionsOn = Boolean(data.talkers?.enabled);
  const top = statsPageTop(hubs, data, "qsos");
  const netTop = statsPageTop(hubs, data, "nets");
  for (const id of hubs) {
    const card = statsPageEl("article", "stats-hub");
    card.append(statsPageEl("h4", "", nodeName(id)));
    const metrics = [
      ["qsos", "QSOs", qsoNote(data.qso_quiet_seconds)],
      ["qso_longest_seconds", "Longest QSO", "From the start of its first transmission to the end of its last, nets left out"],
      ["qso_average_seconds", "Average QSO", "The QSOs' total length over their number, nets left out"],
      // Fork feature (nets).
      ["nets", "Nets", netNote(data.net_minutes)],
      ["overs", "Overs", "Transmissions this hub heard directly, kerchunks left out"],
      ["transmission_seconds", "Talk time", "How long this hub's transmissions lasted, kerchunks included"],
      ["outside_talkers_peak", data.period === "day" ? "Outside talkers" : "Outside talkers, busiest day",
        "Distinct outside nodes heard in a day; over several days, the busiest day's count"],
    ];
    card.append(statsPageFigures(id, metrics, data));
    if (data.period !== "day") {
      const unit = data.by === "month" ? "month" : "day";
      card.append(statsPageColumns(`QSOs by ${unit}`, id, data, "qsos", null, "QSOs", top));
      card.append(statsPageColumns(`Nets by ${unit}`, id, data, "nets", null, "nets", netTop));
    }
    if (sessionsOn) {
      card.append(statsPageClasses(id, data), statsPageTalkers(id, data));
    } else {
      card.append(statsPageEl("p", "hint", "Connection history is off on this dashboard, so there are no sessions or talkers to show."));
    }
    section.append(card);
  }
  return section;
}

function statsPageClasses(id, data) {
  const now = data.current.total[id] || {};
  const before = data.previous.total[id] || {};
  const compare = statsPageCompare();
  const figure = statsPageEl("figure", "stats-chart");
  figure.append(statsPageEl("figcaption", "", "Sessions by class (counted on the day they connected)"));
  const classes = statsPageClassList();
  const counts = classes.map(([key]) => Number(now[`sessions_${key}`]) || 0);
  const was = classes.map(([key]) => Number(before[`sessions_${key}`]) || 0);
  const top = Math.max(1, ...counts, ...(compare ? was : []));
  classes.forEach(([, label], index) => {
    const row = statsPageEl("div", "stats-row stats-short");
    const track = statsPageEl("span", "stats-track");
    if (counts[index]) {
      const bar = statsPageEl("span", "stats-bar stats-main");
      bar.style.width = `${(counts[index] / top) * 100}%`;
      track.append(bar);
    }
    if (compare && was[index]) {
      const tick = statsPageEl("span", "stats-tick");
      tick.style.left = `${(was[index] / top) * 100}%`;
      track.prepend(tick);
    }
    const text = compare ? `${statsPageCount(counts[index])} (was ${statsPageCount(was[index])})` : statsPageCount(counts[index]);
    row.append(statsPageEl("span", "stats-row-name", label), track, statsPageEl("span", "stats-row-value", text));
    figure.append(row);
  });
  return figure;
}

// Busiest outside talkers on one node: who, class, sessions, overs, talk. The API sends no addresses.
function statsPageTalkers(id, data) {
  const wrap = statsPageEl("div", "stats-talkers");
  wrap.append(statsPageEl("h5", "", "Busiest outside talkers"));
  const items = data.talkers.nodes?.[id] || [];
  const oldest = new Date(Date.now() - data.talkers.keep_days * 86400000).toISOString().slice(0, 10);
  const partial = data.current.from < oldest ? ` Connection history keeps ${data.talkers.keep_days} days, so older sessions are gone.` : "";
  const linked = Boolean(state.boot?.network);
  if (!items.length) {
    wrap.append(statsPageEl("p", "hint", `No ${linked ? "visitor, member or linked node" : "visitor or member"} talked in this period.${partial}`));
    return wrap;
  }
  const table = statsPageEl("table", "heard");
  const head = table.createTHead().insertRow();
  for (const label of ["Who", "Class", "Sessions", "Overs", "Talk"]) head.append(statsPageEl("th", "", label));
  // Sessions is the first to go on a phone (stats.css).
  head.cells[2].className = "stats-optional";
  const body = table.createTBody();
  const classes = Object.fromEntries(STATS_PAGE_CLASSES);
  for (const item of items) {
    const line = body.insertRow();
    const who = line.insertCell();
    who.append(statsPageEl("strong", "", item.remote), item.desc ? ` ${item.desc}` : "");
    line.insertCell().textContent = classes[item.class] || item.class;
    Object.assign(line.insertCell(), { textContent: item.sessions, className: "stats-optional" });
    // A talker's key-ups come over a link, and only RF key-ups can be kerchunks, so every one is an over.
    line.insertCell().textContent = item.keyups;
    line.insertCell().textContent = lengthLabel(item.talk_seconds);
  }
  const scroll = statsPageEl("div", "db-table");
  scroll.append(table);
  const who = linked ? "Visitors, members and linked nodes" : "Visitors and members";
  wrap.append(scroll, statsPageEl("p", "hint", `${who}, by talk time in sessions that connected in this period.${partial}`));
  return wrap;
}

// Without roles there are no hubs; with connection history on, each node gets its talkers.
function statsPageTalkerSection(ids, data) {
  const section = statsPageSection("Busiest outside talkers");
  if (!data.talkers?.enabled) {
    section.append(statsPageEl("p", "hint", "Connection history is off on this dashboard, so there are no talkers to show."));
    return section;
  }
  for (const id of ids) {
    const block = statsPageTalkers(id, data);
    block.querySelector("h5").textContent = nodeName(id);
    section.append(block);
  }
  return section;
}
