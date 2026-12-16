import { hasCoarsePrimaryPointer, isAbortError } from "./shareOrSave";

export type UrlShareOutcome = "shared" | "cancelled" | "fallback";

/**
 * True when this device's primary pointer is coarse and the browser supports
 * the system share sheet (`navigator.share`).
 */
export function hasSystemShareUrl(): boolean {
  return (
    typeof navigator !== "undefined" &&
    typeof navigator.share === "function" &&
    hasCoarsePrimaryPointer()
  );
}

/**
 * Hands a link to the OS share sheet when supported (`navigator.share` and
 * `navigator.canShare?.({ url })`). Returns `"cancelled"` when dismissed
 * (`AbortError`), and `"fallback"` when unsupported or refused (such as
 * `NotAllowedError` after an async mint) so the caller can copy instead.
 */
export async function shareUrlWithSheet(url: string): Promise<UrlShareOutcome> {
  if (
    typeof navigator === "undefined" ||
    typeof navigator.share !== "function"
  ) {
    return "fallback";
  }
  if (typeof navigator.canShare === "function") {
    try {
      if (!navigator.canShare({ url })) {
        return "fallback";
      }
    } catch {
      return "fallback";
    }
  }
  try {
    await navigator.share({ url });
    return "shared";
  } catch (failure) {
    return isAbortError(failure) ? "cancelled" : "fallback";
  }
}
