const PRESSED_BY_ENTER = "button, a[href], summary";

/** Holding Enter on a button or a link is one press. The browser would click on every repeat. */
export function pressOncePerHold(doc: Document = document): () => void {
  const refuseRepeat = (event: KeyboardEvent) => {
    if (!event.repeat || event.key !== "Enter") return;
    // Not `instanceof`: another window has an Element of its own.
    const target = event.target as Partial<Element> | null;
    if (target?.matches?.(PRESSED_BY_ENTER)) event.preventDefault();
  };
  // First, so that a control that keeps the key to itself is covered too.
  doc.addEventListener("keydown", refuseRepeat, true);
  return () => doc.removeEventListener("keydown", refuseRepeat, true);
}
