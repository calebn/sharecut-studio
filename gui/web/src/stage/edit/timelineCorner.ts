export function timelineCorner(
  root: ParentNode | null | undefined,
): HTMLElement | null {
  if (!root) return null;
  // Preserve :scope semantics for Document, DocumentFragment and other roots.
  if (typeof Element === "undefined" || !(root instanceof Element)) {
    return root.querySelector<HTMLElement>(
      ":scope > .edit-timeline-col > .edit-corner",
    );
  }
  // The anchor is remeasured during drags. A scoped descendant query still
  // makes the browser visit the enormous timeline subtree; only these two
  // direct-child levels can match. Read the current DOM, not a cached corner.
  for (
    let column = root.firstElementChild;
    column;
    column = column.nextElementSibling
  ) {
    if (!column.matches(".edit-timeline-col")) continue;
    for (
      let corner = column.firstElementChild;
      corner;
      corner = corner.nextElementSibling
    ) {
      if (corner.matches(".edit-corner")) return corner as HTMLElement;
    }
  }
  return null;
}
