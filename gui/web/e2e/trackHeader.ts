import { expect, type Locator, type Page } from "@playwright/test";

/** A track's header, the root of the stage `TrackHeader` part. */
export const TRACK_HEADER = ".track-headers .sys-track";

/** The select button of every header: it selects the track, and opens its details at once on a tablet or desktop but on a second press on a phone. */
export const TRACK_HEADER_SELECT = ".track-headers .sys-track-main";

/** The select button of the header named `label`; the name is the track's, exactly. */
export function trackHeaderButton(scope: Page | Locator, label: string) {
  return scope
    .locator(".track-headers")
    .getByRole("button", { name: label, exact: true });
}

/** The select button of every header, in column order. */
export function trackHeaderButtons(scope: Page | Locator): Locator {
  return scope.locator(TRACK_HEADER_SELECT);
}

/** The header that holds `inner`. */
export function trackHeaderOf(inner: Locator): Locator {
  return inner.locator("xpath=ancestor::*[contains(@class,'sys-track')][1]");
}

/** Whether the header whose select button is `button` is the phone's avatar form. */
export function onPhoneHeader(button: Locator): Promise<boolean> {
  return button.evaluate(
    (element) =>
      element.closest(".sys-track")?.getAttribute("data-form") === "phone",
  );
}

/** How a header's select button is pressed: a mouse click, a touch tap, Enter with focus, a bare click event, or the caller's own press (a pointer with receipts, say). */
export type HeaderPress =
  | "click"
  | "tap"
  | "enter"
  | "dispatch"
  | ((button: Locator) => Promise<void>);

async function pressHeader(button: Locator, how: HeaderPress) {
  if (typeof how === "function") await how(button);
  else if (how === "tap") await button.tap();
  else if (how === "enter") {
    await button.focus();
    await button.press("Enter");
  } else if (how === "dispatch") await button.dispatchEvent("click");
  else await button.click();
}

/**
 * Opens the details of a track: one press of its select button, and on a phone, when the
 * Inspector sheet is still not open after it, a second one. The first press only selects unless
 * the track was already the only selected track, so this holds whatever the selection was before
 * (none, another track, a multi-selection, a range, a clip on this track).
 */
export async function inspectTrack(
  scope: Page | Locator,
  target: string | Locator,
  how: HeaderPress = "click",
): Promise<void> {
  const button =
    typeof target === "string" ? trackHeaderButton(scope, target) : target;
  const phone = await onPhoneHeader(button);
  await pressHeader(button, how);
  if (!phone) return;
  await expect(button).toHaveAttribute("aria-pressed", "true");
  const sheet = button
    .page()
    .getByRole("dialog", { name: "Inspector", exact: true });
  const open = await sheet
    .waitFor({ state: "visible", timeout: 750 })
    .then(() => true)
    .catch(() => false);
  if (open) return;
  await pressHeader(button, how);
}
