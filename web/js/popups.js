// Fork feature (popup close). Every <dialog> closes the same way: a ✕ in its
// top right corner, Escape, or a click outside it, and focus goes back to
// whatever opened it. A dialog holding typed but unsaved input ignores the
// click outside, so a stray click doesn't lose work; ✕ and Escape still close
// it. Escape also closes an open dropdown menu (Settings, Account, ...), which
// already closed on a click outside.
//
// Loaded before the other page scripts. It adopts every <dialog> in the page
// as it loads; a script that builds a dialog later calls popup(dialog) once.
// Open a dialog with dialog.showModal() as usual: the adopted dialog notes
// its opener there. A drawer is a <dialog> styled to slide in from the side.
//
// popup(dialog, options) adopts a dialog, or updates its options:
//   close()    runs for ✕, Escape and a click outside, in place of
//              dialog.close(), for example to confirm discarding work.
//              Work every close needs (saving, clearing a field) belongs on
//              the dialog's "close" event instead.
//   unsaved()  true while the dialog holds unsaved work. The default,
//              popupTyped(dialog), is true once a text field has been changed
//              by hand since the dialog opened or its form was reset.

const POPUPS = new WeakMap();
// Choices and filters, not typed work: losing a search to a stray click costs nothing.
const POPUP_UNTYPED = new Set(["checkbox", "radio", "search", "file", "range", "button", "submit", "reset", "image", "hidden"]);
let popupLastClick = null;

function popup(dialog, options = {}) {
  const known = POPUPS.get(dialog);
  if (known) {
    Object.assign(known, options);
    return;
  }
  const entry = { close: null, unsaved: null, ...options, opener: null, before: new Map(), downOutside: false };
  POPUPS.set(dialog, entry);
  const x = document.createElement("button");
  x.type = "button";
  x.className = "popup-x";
  x.textContent = "✕";
  x.title = "Close (Esc)";
  x.setAttribute("aria-label", "Close");
  x.addEventListener("click", () => popupClose(dialog));
  dialog.prepend(x);

  dialog.showModal = () => {
    if (!dialog.open) {
      const active = document.activeElement;
      entry.opener = active && active !== document.body ? active : popupLastClick;
      entry.before.clear();
    }
    // Disabled for the moment it opens, so the dialog's first field still gets the focus.
    x.disabled = true;
    try {
      HTMLDialogElement.prototype.showModal.call(dialog);
    } finally {
      x.disabled = false;
    }
    if (!dialog.contains(document.activeElement) || document.activeElement === dialog) x.focus();
  };

  dialog.addEventListener("cancel", (event) => {
    // A file input's picker fires its own cancel, which bubbles up to here. The browser
    // won't let a second Escape in a row (with no click or typing between) be refused,
    // so that one closes without asking a question whose answer it would ignore.
    if (event.target !== dialog || !entry.close || !event.cancelable) return;
    event.preventDefault();
    entry.close();
  });
  // Both ends of the click must be outside: a drag that selects text and ends on the backdrop is not a close.
  dialog.addEventListener("pointerdown", (event) => {
    entry.downOutside = popupOutside(dialog, event);
  });
  dialog.addEventListener("click", (event) => {
    const outside = entry.downOutside && popupOutside(dialog, event);
    entry.downOutside = false;
    if (outside && !popupUnsaved(dialog)) popupClose(dialog);
  });
  dialog.addEventListener("focusin", (event) => {
    if (popupTypeable(event.target) && !entry.before.has(event.target)) entry.before.set(event.target, event.target.value);
  });
  // A reset form starts clean: take its fields' values again once the reset is done.
  dialog.addEventListener("reset", (event) => {
    queueMicrotask(() => {
      for (const field of entry.before.keys()) {
        if (event.target.contains(field)) entry.before.set(field, field.value);
      }
    });
  });
  dialog.addEventListener("close", () => {
    const target = popupReturnTo(entry.opener);
    entry.opener = null;
    target?.focus();
  });
}

function popupClose(dialog) {
  const entry = POPUPS.get(dialog);
  if (entry?.close) entry.close();
  else dialog.close();
}

// A click on the backdrop lands on the dialog itself, as does one on its padding, so the box decides.
function popupOutside(dialog, event) {
  if (event.target !== dialog) return false;
  const box = dialog.getBoundingClientRect();
  return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
}

// getClientRects, not checkVisibility, which older Safari lacks: an element that isn't rendered has none.
function popupShown(element) {
  return element.getClientRects().length > 0;
}

function popupTypeable(field) {
  if (field instanceof HTMLTextAreaElement) return true;
  return field instanceof HTMLInputElement && !POPUP_UNTYPED.has(field.type);
}

function popupTyped(dialog) {
  const entry = POPUPS.get(dialog);
  if (!entry) return false;
  for (const [field, value] of entry.before) {
    if (field.isConnected && !field.disabled && popupShown(field) && field.value !== value) return true;
  }
  return false;
}

function popupUnsaved(dialog) {
  const entry = POPUPS.get(dialog);
  return entry?.unsaved ? Boolean(entry.unsaved()) : popupTyped(dialog);
}

// Menu items close their menu as they open a dialog, so focus goes back to the menu's button instead.
function popupReturnTo(opener) {
  if (!opener?.isConnected) return null;
  const menu = opener.closest("details");
  if (menu && !menu.open && opener.parentElement !== menu) return menu.querySelector(":scope > summary");
  return popupShown(opener) ? opener : null;
}

// Capture phase, because the tile and hub card buttons stop their clicks from bubbling.
document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  popupLastClick = event.target.closest("button, summary, a[href], input, select, textarea, [tabindex]");
}, true);

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog:modal")) return;
  const menu = document.querySelector("details.menu[open]");
  if (!menu) return;
  menu.open = false;
  menu.querySelector(":scope > summary")?.focus();
});

for (const dialog of document.querySelectorAll("dialog")) popup(dialog);
