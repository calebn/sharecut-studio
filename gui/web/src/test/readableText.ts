const NAMING_ATTRIBUTES = [
  "aria-label",
  "title",
  "placeholder",
  "aria-description",
  "data-tip",
  "data-tip-detail",
];

function descriptions(el: Element): string[] {
  const ids = el.getAttribute("aria-describedby")?.split(/\s+/) ?? [];
  return ids.map((id) => {
    const node = el.ownerDocument.getElementById(id);
    const said =
      node instanceof HTMLImageElement ? node.alt : node?.textContent;
    return said?.trim() ?? "";
  });
}

/** A screen reader speaks the naming and description attributes and a tooltip shows its own, so a copy rule has to read them as well as the text. */
export function readableText(root: HTMLElement): string[] {
  const out: string[] = [];
  const text = root.textContent?.trim();
  if (text) out.push(text);
  for (const el of [root, ...root.querySelectorAll("*")]) {
    for (const attribute of NAMING_ATTRIBUTES) {
      const value = el.getAttribute(attribute)?.trim();
      if (value) out.push(value);
    }
    out.push(...descriptions(el).filter(Boolean));
  }
  return out;
}

/** The strings in `root` that still name the room list "Notes". */
export function notesNaming(root: HTMLElement): string[] {
  return readableText(root).filter((text) => /\bnotes?\b/i.test(text));
}
