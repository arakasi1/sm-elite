// Fork feature (manager verbs). With node roles configured, people who may
// control a node get Move (Add for a repeater with exclusive = no) and
// Disconnect in a menu on each repeater tile, Add on each hub card, Move on a partner
// hub's card (a hub with an operator tag), and a ✕ on each hub connection.
// The server plans every verb, asks a question back when it would leave a
// repeater in no hub (answered inline, here), and keeps the Undo.
//
// Loaded after network.js and before app.js; uses their globals (state, $,
// api, canCommand, networkNode, nodeLabel, labelled, nodeName, ...) only when
// called. network.js calls fillTileVerbs, fillHubVerbs and fillRowVerbs once,
// as it builds a tile, a hub card or a row.

const VERB_UNDO_MS = 10000;
const NODE_NUMBER = /^\d+$/;

function verbButton(label, title, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "ghost tiny verb";
  button.textContent = label;
  button.title = title;
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    onClick(button);
  });
  return button;
}

// A tile's verbs sit in a small menu in its header (arakasi1/sm-elite#68); their questions still show
// on the tile, in .tile-actions, since the menu closes as a verb starts.
function fillTileVerbs(tile, id) {
  if (!canCommand(id)) return;
  const exclusive = networkNode(id)?.exclusive !== false;
  const verb = exclusive ? "Move" : "Add";
  const name = nodeLabel(id) || id;
  const slot = tile.querySelector(".tile-actions");
  const menu = document.createElement("details");
  menu.className = "menu tile-menu";
  const summary = document.createElement("summary");
  summary.textContent = "⋯";
  summary.title = `${verb} or disconnect ${name}`;
  summary.setAttribute("aria-label", `Actions for ${name}`);
  const panel = document.createElement("div");
  panel.className = "menu-panel";
  panel.setAttribute("role", "menu");
  panel.append(
    menuItem(`${verb}…`, exclusive ? `Move ${name} to a hub, replacing its link` : `Add ${name} to another hub`, menu,
      () => openPicker({ kind: "move", node: id, title: `${verb} ${nodeName(id)} to…`, host: slot })),
    menuItem("Disconnect", `Take ${name} off every link`, menu,
      (item) => runVerb("disconnect", { node: id }, slot, item)),
  );
  menu.append(summary, panel);
  // A click outside closes it, as it does every menu (wireMenus), and so does Escape, back to its button.
  menu.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !menu.open) return;
    event.stopPropagation();
    menu.open = false;
    summary.focus();
  });
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    // The panel hangs left from the button; near the left edge (a phone's first column) slide it back on screen.
    panel.style.right = "";
    const left = panel.getBoundingClientRect().left;
    if (left < 8) panel.style.right = `${left - 8}px`;
  });
  tile.querySelector("header").append(menu);
}

// An item in a menu built here or in advanced.js (the hub card's More): it closes its menu, then acts.
function menuItem(label, title, menu, onClick) {
  const item = document.createElement("button");
  item.type = "button";
  item.className = "menu-item";
  item.setAttribute("role", "menuitem");
  item.textContent = label;
  if (title) item.title = title;
  item.addEventListener("click", () => {
    menu.open = false;
    onClick(item);
  });
  return item;
}

function fillHubVerbs(card, id) {
  const ask = document.createElement("div");
  ask.className = "verb-slot";
  card.querySelector(".on-air").before(ask);
  if (!canCommand(id)) return;
  card.querySelector(".hub-actions").append(
    verbButton("Add", `Add a node to ${nodeLabel(id) || id}`,
      () => openPicker({ kind: "add", node: id, title: `Add to ${nodeName(id)}…`, host: ask })),
  );
  // A partner hub joins another hub, or visits an outside node, as a repeater moves.
  if (isPartnerHub(id)) {
    card.querySelector(".hub-actions").append(
      verbButton("Move", `Move ${nodeLabel(id) || id} to a hub or an outside node, replacing its hub link`,
        () => openPicker({ kind: "move", node: id, title: `Move ${nodeName(id)} to…`, host: ask })),
    );
  }
}

function isPartnerHub(id) {
  return networkNode(id)?.role === "hub" && Boolean(networkNode(id)?.operator);
}

function fillRowVerbs(card, row, hub, id) {
  // App clients have no node number to drop by; ✕ is for links.
  if (!NODE_NUMBER.test(id) || !canCommand(hub)) return;
  const name = nodeLabel(id) || id;
  row.querySelector(".row-actions").append(
    verbButton("✕", `Remove ${name} from ${nodeLabel(hub) || hub}`,
      (button) => runVerb("remove", { node: hub, target: id }, card.querySelector(".verb-slot"), button)),
  );
}

// ---- Running a verb ----

async function runVerb(verb, body, askHost, button = null) {
  if (button) button.disabled = true;
  const working = verbToast("Working…", { lasting: true });
  try {
    let data = await api(`/api/network/${verb}`, { method: "POST", body });
    if (data.confirm) {
      working.remove();
      if (!await askInline(askHost, data.confirm)) return null;
      verbToast("Working…", { lasting: true, replaces: working });
      data = await api(`/api/network/${verb}`, { method: "POST", body: { ...body, confirm: true } });
    }
    // Whatever happened, the server's Undo now belongs to this change, or is gone.
    for (const old of document.querySelectorAll(".verb-toast.undoable")) old.remove();
    if (data.ok) verbToast(data.message, { undo: data.undo });
    else verbToast(data.error || "That did not work.", { failed: true });
    return data;
  } catch (error) {
    verbToast(error.message, { failed: true });
    return null;
  } finally {
    for (const item of document.querySelectorAll(".verb-toast.working")) item.remove();
    if (button) button.disabled = false;
  }
}

// An inline question with Yes / Cancel, in place of the slot's content until answered.
function askInline(host, question) {
  return new Promise((resolve) => {
    host.querySelector(".verb-ask")?.dispatchEvent(new Event("cancel"));
    const box = document.createElement("div");
    box.className = "verb-ask";
    box.setAttribute("role", "alertdialog");
    const text = document.createElement("span");
    text.textContent = question;
    const done = (answer) => {
      box.remove();
      resolve(answer);
    };
    const yes = document.createElement("button");
    yes.type = "button";
    yes.className = "danger tiny";
    yes.textContent = "Yes";
    yes.addEventListener("click", () => done(true));
    const no = document.createElement("button");
    no.type = "button";
    no.className = "ghost tiny";
    no.textContent = "Cancel";
    no.addEventListener("click", () => done(false));
    box.addEventListener("cancel", () => done(false));
    box.append(text, yes, no);
    host.append(box);
    yes.focus();
  });
}

function verbToast(text, { undo = 0, failed = false, lasting = false, replaces = null } = {}) {
  replaces?.remove();
  // The server keeps one Undo per user, for the latest change only.
  if (undo) for (const old of document.querySelectorAll(".verb-toast.undoable")) old.remove();
  const box = document.createElement("div");
  box.className = "toast verb-toast";
  box.classList.toggle("failed", failed);
  box.classList.toggle("working", lasting);
  box.setAttribute("role", failed ? "alert" : "status");
  const words = document.createElement("span");
  words.textContent = text;
  box.append(words);
  if (undo) {
    box.classList.add("undoable");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost tiny";
    button.textContent = "Undo";
    button.addEventListener("click", async () => {
      box.remove();
      // Undo asks too when it would leave a repeater in no hub; the question shows in the toast strip.
      const ask = document.createElement("div");
      ask.className = "verb-slot";
      $("toasts").append(ask);
      try {
        await runVerb("undo", {}, ask);
      } finally {
        ask.remove();
      }
    });
    box.append(" ", button);
  }
  $("toasts").append(box);
  if (!lasting) setTimeout(() => box.remove(), undo ? undo * 1000 || VERB_UNDO_MS : 6000);
  return box;
}

// ---- The picker: our hubs (or repeaters), favorites, then the node directory ----

function verbPicker() {
  let dialog = $("verb-picker");
  if (dialog) return dialog;
  dialog = document.createElement("dialog");
  dialog.id = "verb-picker";
  dialog.className = "wide verb-picker";
  dialog.innerHTML = `
    <h2 class="pick-title"></h2>
    <p class="pick-note hint" hidden></p>
    <div class="pick-ours"></div>
    <div class="pick-more">
      <div class="pick-favorites"></div>
      <label>Find a node <input class="pick-q" type="search" autocomplete="off" spellcheck="false"
        placeholder="Callsign, city, hub name, or node number"></label>
      <div class="pick-results"></div>
    </div>
    <div class="pick-ask"></div>
    <div class="dialog-actions"><button type="button" class="ghost pick-cancel">Cancel</button></div>`;
  dialog.querySelector(".pick-cancel").addEventListener("click", () => dialog.close());
  let timer = null;
  dialog.querySelector(".pick-q").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => searchPicker(dialog, event.target.value.trim()), 250);
  });
  document.body.append(dialog);
  return dialog;
}

function linkedTo(id) {
  return new Set((state.nodes.get(String(id))?.conns || []).map((conn) => String(conn.node)));
}

function openPicker(job) {
  const dialog = verbPicker();
  dialog.job = job;
  dialog.querySelector(".pick-title").textContent = job.title;
  dialog.querySelector(".pick-ask").replaceChildren();
  dialog.querySelector(".pick-q").value = "";
  dialog.querySelector(".pick-results").replaceChildren();
  const linked = linkedTo(job.node);
  const fromHubs = job.kind === "move" && networkNode(job.node)?.control === "hub";
  const hubs = (state.network?.hubs || []).filter((hub) => hub !== job.node);
  // Add on a partner hub's card also joins it to a club hub; a club hub's lists only the partner hubs.
  const joinable = (hub) => isPartnerHub(hub) || isPartnerHub(job.node);
  const ours = job.kind === "move"
    ? hubs.filter((hub) => !linked.has(hub))
    : [...Object.keys(state.network?.repeaters || {}), ...hubs.filter(joinable)].filter((id) => !linked.has(id));
  pickList(dialog.querySelector(".pick-ours"), ours.map((id) => ({ id, parts: labelled(id, `${id} · ${ourDesc(id)}`) })));
  const note = dialog.querySelector(".pick-note");
  note.hidden = !fromHubs;
  note.textContent = fromHubs ? "Its links are made from the hubs, so it can only move into a hub." : "";
  dialog.querySelector(".pick-more").hidden = fromHubs;
  const favorites = state.favorites
    .filter((item) => item.node && NODE_NUMBER.test(item.node) && !linked.has(item.node) && !networkNode(item.node))
    .map((item) => ({ id: item.node, parts: [pickLine(item.node, item.call, item.detail || item.label)] }));
  pickList(dialog.querySelector(".pick-favorites"), favorites, "Favorites");
  dialog.showModal();
}

function ourDesc(id) {
  return state.nodes.get(String(id))?.desc || "";
}

function pickLine(node, call, desc) {
  return [node, call, desc].filter(Boolean).join(" · ");
}

function pickList(host, items, heading = "") {
  host.replaceChildren();
  if (!items.length) return;
  if (heading) {
    const title = document.createElement("h3");
    title.textContent = heading;
    host.append(title);
  }
  const list = document.createElement("ul");
  list.className = "pick-list";
  for (const item of items) {
    const entry = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost pick";
    button.dataset.node = item.id;
    button.replaceChildren(...item.parts);
    button.addEventListener("click", () => pick(item.id, button));
    entry.append(button);
    list.append(entry);
  }
  host.append(list);
}

async function searchPicker(dialog, query) {
  const host = dialog.querySelector(".pick-results");
  if (query.length < 2) {
    host.replaceChildren();
    return;
  }
  try {
    const data = await api(`/api/directory?q=${encodeURIComponent(query)}&limit=15`);
    const linked = linkedTo(dialog.job.node);
    const items = (data.items || []).filter((item) => !linked.has(item.node) && item.node !== dialog.job.node);
    pickList(host, items.map((item) => ({ id: item.node, parts: [pickLine(item.node, item.call, item.desc)] })));
    if (!items.length) host.textContent = `No nodes match "${query}".`;
  } catch (error) {
    host.textContent = error.message;
  }
}

async function pick(target, button) {
  const dialog = verbPicker();
  const job = dialog.job;
  const data = await runVerb(job.kind, { node: job.node, target }, dialog.querySelector(".pick-ask"), button);
  if (data?.ok || data?.error) dialog.close();
}
