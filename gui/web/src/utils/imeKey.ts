import type { KeyboardEvent as ReactKeyboardEvent } from "react";

const IME_KEYCODE = 229;

type NativeKey = Pick<KeyboardEvent, "isComposing" | "keyCode">;

/**
 * True for a key that an input method takes for itself, such as the Enter that accepts a
 * candidate or the Escape that drops it. Safari sends keyCode 229 without isComposing.
 */
export function isImeKey(event: NativeKey | ReactKeyboardEvent): boolean {
  const { isComposing, keyCode } =
    "nativeEvent" in event ? event.nativeEvent : event;
  return isComposing || keyCode === IME_KEYCODE;
}
