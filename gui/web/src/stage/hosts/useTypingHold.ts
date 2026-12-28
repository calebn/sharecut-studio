import { type FocusEvent, type PointerEvent, useRef, useState } from "react";

const TEXT_FIELD =
  'textarea, input:not([type="checkbox"], [type="radio"], [type="range"])';

const isTextField = (el: EventTarget | null) =>
  el instanceof Element && el.matches(TEXT_FIELD);

/**
 * Whether someone is typing on the page that `pageKey` names. Showing someone
 * else's change mounts that page again, which would end the typing, so Deliver
 * waits until the field is left. A press that leaves the field is held to its
 * end, or the button under it would be gone before the click.
 */
export function useTypingHold(pageKey: string) {
  const [heldKey, setHeldKey] = useState<string | null>(null);
  const pressing = useRef(false);

  // The click comes after the pointer is let go and, on a touch screen, after the blur.
  const letGo = (root: HTMLElement) =>
    setTimeout(() => {
      const active = document.activeElement;
      if (!root.contains(active) || !isTextField(active)) setHeldKey(null);
    });
  return {
    typing: heldKey === pageKey,
    handlers: {
      onFocus: (event: FocusEvent) => {
        if (isTextField(event.target)) setHeldKey(pageKey);
      },
      onBlur: (event: FocusEvent<HTMLElement>) => {
        if (!pressing.current) letGo(event.currentTarget);
      },
      onPointerDownCapture: (event: PointerEvent<HTMLElement>) => {
        const root = event.currentTarget;
        const end = () => {
          window.removeEventListener("pointerup", end);
          window.removeEventListener("pointercancel", end);
          pressing.current = false;
          letGo(root);
        };
        pressing.current = true;
        window.addEventListener("pointerup", end);
        window.addEventListener("pointercancel", end);
      },
    },
  };
}
