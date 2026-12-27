import { isOff } from "../utils/isOff";

/** The first control that can act, else the first: where focus starts. */
export const firstOn = <T extends Element>(controls: readonly T[]) =>
  controls.find((el) => !isOff(el)) ?? controls[0];

/** A gate keeps keyboard focus. Focus left by a mouse press goes, as it does
 *  from a native disabled button, so Space plays again. A menu row keeps it,
 *  since the menu closes when focus leaves, and so does a busy button. */
export function releasePointerFocus(doc: Document = document): () => void {
  let watch: MutationObserver | undefined;
  const onFocus = ({ target }: FocusEvent) => {
    watch?.disconnect();
    if (
      !(target instanceof HTMLButtonElement) ||
      target.closest('[role="menu"]')
    )
      return;
    watch = new MutationObserver(() => {
      // Read now: a short request can clear the gate before the next frame.
      if (!isOff(target) || target.getAttribute("aria-busy") === "true") return;
      // A frame later, so a handoff that reads the focused element runs first.
      requestAnimationFrame(() => {
        if (doc.activeElement === target && !target.matches(":focus-visible"))
          target.blur();
      });
    });
    watch.observe(target, { attributeFilter: ["aria-disabled"] });
  };
  doc.addEventListener("focusin", onFocus);
  return () => {
    watch?.disconnect();
    doc.removeEventListener("focusin", onFocus);
  };
}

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
