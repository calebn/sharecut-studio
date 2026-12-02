/** The card's next action to focus: its status action, then its setup action, then its heading. */
export function focusSetupAction(
  root: HTMLElement,
  preferStatusAction: boolean,
  preventScroll = false,
): boolean {
  const next =
    (preferStatusAction
      ? root.querySelector<HTMLElement>(".sys-status-actions button")
      : null) ??
    root.querySelector<HTMLElement>(".sys-setup-actions button") ??
    root.querySelector<HTMLElement>("h1, h2, h3, h4, [role='heading']");
  if (!next) return false;
  if (!next.matches("button")) next.tabIndex = -1;
  next.focus({ preventScroll });
  return true;
}
