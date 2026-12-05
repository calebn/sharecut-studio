export const UNAVAILABLE_REASON = "This action is unavailable right now.";

/**
 * Normalizes a `disabledReason` string: omitted (`null` / `undefined`) means
 * enabled (`undefined`), whereas empty or whitespace-only text keeps the
 * control disabled with `UNAVAILABLE_REASON`.
 */
export function unavailableReason(
  reason: string | null | undefined,
): string | undefined {
  if (reason == null) return undefined;
  return reason.trim() === "" ? UNAVAILABLE_REASON : reason;
}

/** True when a `disabledReason` disables its control (including empty strings). */
export function isUnavailable(reason: string | null | undefined): boolean {
  return unavailableReason(reason) !== undefined;
}
