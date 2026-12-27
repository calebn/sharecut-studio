/** Turned off, natively or as a gate. A gate takes focus but does nothing. */
export const isOff = (el: Element) =>
  el.matches(":disabled, [aria-disabled='true']");
