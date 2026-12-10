// Fork feature (Advanced drawer). With node roles configured, managers act
// through the verbs (js/verbs.js) and never see the old control bar. Admins
// get it folded into a closed Advanced drawer (Connect, Monitor, Local
// monitor, Disconnect, Disconnect all, DTMF, More commands, Who can connect),
// and Announce and Schedule move to a menu on each hub card, with that hub as
// the node. The server refuses Disconnect all and DTMF to non-admins.
//
// Loaded after verbs.js and before app.js; uses app.js globals (state, $, api,
// canCommand, setLocalNode, openSounds, openSchedule, ...) only when called.
// renderControl calls foldAdvanced; network.js calls fillHubMenu once per hub card.

const ADVANCED_KEY = "smelite-advanced-open";

// Wraps the control bar renderControl just built in a drawer, closed unless
// the admin left it open (renderControl rebuilds it on every node pick).
function foldAdvanced(bar) {
  const drawer = document.createElement("details");
  drawer.className = "advanced-drawer";
  drawer.open = sessionStorage.getItem(ADVANCED_KEY) === "1";
  const summary = document.createElement("summary");
  const title = document.createElement("span");
  title.className = "advanced-title";
  title.textContent = "Advanced";
  const hint = document.createElement("span");
  hint.className = "advanced-hint muted";
  hint.textContent = "Raw link commands, DTMF and Disconnect all. Admins only.";
  summary.append(title, hint);
  const body = document.createElement("div");
  body.className = "advanced-body";
  body.append(...bar.children);
  drawer.append(summary, body);
  drawer.addEventListener("toggle", () => {
    sessionStorage.setItem(ADVANCED_KEY, drawer.open ? "1" : "0");
    bar.classList.toggle("advanced-open", drawer.open);
  });
  bar.classList.add("advanced");
  bar.classList.toggle("advanced-open", drawer.open);
  bar.replaceChildren(drawer);
}

// ---- The hub card menu: Announce and Schedule on this hub ----

function fillHubMenu(card, id) {
  if (!canCommand(id)) return;
  const menu = document.createElement("details");
  menu.className = "menu hub-menu";
  const summary = document.createElement("summary");
  summary.textContent = "More";
  summary.title = `Announce and Schedule on ${nodeLabel(id) || id}`;
  const panel = document.createElement("div");
  panel.className = "menu-panel";
  panel.setAttribute("role", "menu");
  panel.append(
    hubMenuItem("Announce", menu, () => announceOn(id)),
    hubMenuItem("Schedule", menu, () => scheduleOn(id)),
  );
  menu.append(summary, panel);
  menu.addEventListener("click", (event) => event.stopPropagation());
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    for (const other of document.querySelectorAll("details.menu[open]")) {
      if (other !== menu) other.open = false;
    }
  });
  card.querySelector(".hub-actions").append(menu);
}

function hubMenuItem(label, menu, onClick) {
  const item = document.createElement("button");
  item.type = "button";
  item.className = "menu-item";
  item.setAttribute("role", "menuitem");
  item.textContent = label;
  item.addEventListener("click", () => {
    menu.open = false;
    onClick();
  });
  return item;
}

async function announceOn(hub) {
  if (!setLocalNode(hub)) return;
  sounds_state.node = hub;
  await openSounds();
  if (!$("sounds-dialog").open) return;
  // This hub is the node; the dialog's node picker would only invite a slip.
  $("sounds-node-wrap").hidden = true;
  helperNote(sounds_state.info?.helper === false);
}

// Shown to admins when the root helper can't save files on this server, in
// place of the Save and Upload controls the server has turned off.
function helperNote(show) {
  let note = $("sounds-helper-note");
  if (!note) {
    note = document.createElement("p");
    note.id = "sounds-helper-note";
    note.className = "hint";
    note.textContent = "Saving and uploading announcements need SM-Elite's root helper, which is off on this server "
      + "([admin] enabled = no, or its sudoers rule is missing). Typed speech and the sounds listed here still play.";
    $("sound-upload").before(note);
  }
  note.hidden = !show;
}

async function scheduleOn(hub) {
  if (!setLocalNode(hub)) return;
  await openSchedule();
}
