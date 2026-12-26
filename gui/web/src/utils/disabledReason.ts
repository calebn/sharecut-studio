export const UNAVAILABLE_REASON = "This action is unavailable right now.";

/** A short wait on a request this control itself sent. Keeps native `disabled`. */
export type SelfWait = { readonly selfWait: string };

/** A string is a gate. `selfWait(...)` marks the exception. */
export type DisabledReason = string | SelfWait;

export const selfWait = (text: string): SelfWait => ({ selfWait: text });

/**
 * Normalizes a `disabledReason`: omitted (`null` / `undefined`) means
 * enabled (`undefined`), whereas empty or whitespace-only text keeps the
 * control disabled with `UNAVAILABLE_REASON`.
 */
export function unavailableReason(
  reason: DisabledReason | null | undefined,
): string | undefined {
  if (reason == null) return undefined;
  const text = typeof reason === "string" ? reason : reason.selfWait;
  return text.trim() === "" ? UNAVAILABLE_REASON : text;
}

/** True when a `disabledReason` disables its control (including empty strings). */
export function isUnavailable(
  reason: DisabledReason | null | undefined,
): boolean {
  return unavailableReason(reason) !== undefined;
}
