const SCROLLPORTS = ".dv-page, .dv-bench, .dv-wide";

export type Scrollport = {
  node: HTMLElement;
  top: number;
  bottom: number;
};

/** The nearest Deliver scroller above `el`, with its visible bottom clear of any scroll padding (the sticky foot). */
export function scrollportOf(el: Element): Scrollport | null {
  const view = el.ownerDocument.defaultView;
  if (!view) return null;
  for (
    let node = el.closest<HTMLElement>(SCROLLPORTS);
    node;
    node = node.parentElement?.closest<HTMLElement>(SCROLLPORTS) ?? null
  ) {
    const style = view.getComputedStyle(node);
    if (style.overflowY !== "auto" && style.overflowY !== "scroll") continue;
    const rect = node.getBoundingClientRect();
    const pad = Number.parseFloat(style.scrollPaddingBlockEnd);
    return {
      node,
      top: rect.top,
      bottom: rect.bottom - (Number.isFinite(pad) ? pad : 0),
    };
  }
  return null;
}
