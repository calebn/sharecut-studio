/** Where focus goes when a card leaves: the next card, else the stage heading. */
export function pastTarget(card: Element): HTMLElement | null {
  const next = card.nextElementSibling;
  return (
    next?.querySelector<HTMLElement>(":scope > .sys-group") ??
    card
      .closest("[data-stage-host]")
      ?.querySelector<HTMLElement>("#record-room") ??
    card.closest<HTMLElement>("[data-stage-host]")
  );
}

export function focusTarget(target: HTMLElement | null | undefined) {
  if (target && !target.hasAttribute("tabindex")) {
    target.tabIndex = -1;
  }
  target?.focus();
}

/** Moves focus off a card that is leaving. */
export function focusPast(card: Element) {
  focusTarget(pastTarget(card));
}
