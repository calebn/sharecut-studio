/** Turned off, natively or as a gate. A gate takes focus but does nothing. */
export const isOff = (el: Element) =>
  el.matches(":disabled, [aria-disabled='true']");

/** The first control that can act, else the first: where focus starts. */
export const firstOn = <T extends Element>(controls: readonly T[]) =>
  controls.find((el) => !isOff(el)) ?? controls[0];

export function isValidFocusTarget(
  target: HTMLElement | null,
): target is HTMLElement {
  if (
    !target?.isConnected ||
    isOff(target) ||
    target.closest("[inert], [hidden]")
  )
    return false;
  const view = target.ownerDocument.defaultView;
  const visibility = view?.getComputedStyle(target).visibility;
  if (visibility === "hidden" || visibility === "collapse") return false;
  for (
    let ancestor: HTMLElement | null = target;
    ancestor;
    ancestor = ancestor.parentElement
  ) {
    if (view?.getComputedStyle(ancestor).display === "none") return false;
  }
  return true;
}
