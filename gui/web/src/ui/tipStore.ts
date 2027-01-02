/**
 * Hidden text for `aria-describedby`. An `<img alt>` says it without being page text, so text queries do not find it.
 * The box sits on `<html>`, after `<body>`: Chromium gives no description from `<head>`. An entry is never edited or
 * removed, so an id stays good for as long as anything holds it.
 */
const BOX = "data-tip-store";

let box: HTMLElement | undefined;
const ids = new Map<string, string>();
const attrsByText = new Map<string, { "aria-describedby": string }>();

/** An earlier copy of this module may have left a box, and its ids must not be given out again. */
function store(): HTMLElement {
  const root = document.documentElement;
  box ??= root.querySelector<HTMLElement>(`:scope > [${BOX}]`) ?? undefined;
  if (!box) {
    box = document.createElement("div");
    box.hidden = true;
    box.setAttribute(BOX, "");
  }
  if (box.parentNode !== root) root.append(box);
  return box;
}

/** Points a control at hidden text that says `text`. The same text always gives the same id. */
export function describedBy(text: string): { "aria-describedby"?: string } {
  if (!text.trim() || typeof document === "undefined") return {};
  const cached = attrsByText.get(text);
  if (cached && box?.isConnected) return cached;
  const holder = store();
  let id = ids.get(text);
  if (!id) {
    id = `tip-${holder.childElementCount + 1}`;
    const entry = document.createElement("img");
    entry.id = id;
    entry.alt = text;
    holder.append(entry);
    ids.set(text, id);
  }
  const attrs = { "aria-describedby": id };
  attrsByText.set(text, attrs);
  return attrs;
}
