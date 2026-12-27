/** Return whether a mouse press landed on the panel's own scrollbar track. */
export function pressedOnScrollbar(
  panel: HTMLElement,
  event: MouseEvent,
): boolean {
  const box = panel.getBoundingClientRect();
  const x = event.clientX - box.left - panel.clientLeft;
  const y = event.clientY - box.top - panel.clientTop;
  return (
    (panel.clientWidth > 0 && x >= panel.clientWidth) ||
    (panel.clientHeight > 0 && y >= panel.clientHeight)
  );
}

/** Focus the menuitem under a primary button press without triggering a blur. */
export function focusMenuItemOnMouseDown(
  panel: HTMLElement,
  event: {
    button: number;
    target: EventTarget | null;
    preventDefault: () => void;
  },
): boolean {
  const view = panel.ownerDocument.defaultView;
  if (event.button !== 0 || !view || !(event.target instanceof view.Element)) {
    return false;
  }
  const item =
    event.target.closest<HTMLElement>('[role^="menuitem"]') ??
    event.target
      .closest("label")
      ?.querySelector<HTMLElement>('[role^="menuitem"]');
  if (!item || !panel.contains(item)) return false;
  event.preventDefault();
  item.focus({ preventScroll: true });
  return true;
}
