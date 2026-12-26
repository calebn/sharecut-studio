import { useEffect, useLayoutEffect, useRef } from "react";
import { isOff } from "../../ui/focusTarget";

type Lost = {
  el: Element;
  key: string | null;
  then: string | null;
  list: string | null;
  index: number;
  /** Whether it was off at the last look: a gate that keeps focus is not lost. */
  off: boolean;
};

const FOCUSABLE = "input, button, [tabindex]";

/**
 * Keeps keyboard focus inside the stage when the focused control goes away,
 * disables, or turns into a gate while it holds focus. It lands on an element with the same `data-focus-key`, else the
 * first enabled one named by its `data-focus-then`, else the item now at the
 * same place in the same `data-focus-list`, else the stage root.
 */
export function useFocusRecovery(root: HTMLElement | null): void {
  const last = useRef<Lost | null>(null);
  const pending = useRef<Lost | null>(null);
  const handoff = useRef<Element | null>(null);

  useEffect(() => {
    if (!root) return;
    const remember = (event: FocusEvent) => {
      const el = event.target;
      if (!(el instanceof Element) || el === root) return;
      pending.current = null;
      handoff.current = null;
      const list = el.closest<HTMLElement>("[data-focus-list]");
      const item = list ? el.closest("li") : null;
      last.current = {
        el,
        key:
          el.closest("[data-focus-key]")?.getAttribute("data-focus-key") ??
          null,
        then:
          el.closest("[data-focus-then]")?.getAttribute("data-focus-then") ??
          null,
        list: list?.getAttribute("data-focus-list") ?? null,
        index: item && list ? [...list.children].indexOf(item) : 0,
        off: isOff(el),
      };
    };
    const clearPending = () => {
      pending.current = null;
    };
    const clearOnFocusOut = (event: FocusEvent) => {
      if (event.target === root) pending.current = null;
      if (event.relatedTarget instanceof Element && event.target !== root) {
        handoff.current = event.target as Element;
        window.setTimeout(() => {
          handoff.current = null;
        }, 0);
      }
    };
    root.addEventListener("focusin", remember);
    root.addEventListener("focusout", clearOnFocusOut);
    root.addEventListener("click", clearPending);
    return () => {
      root.removeEventListener("focusin", remember);
      root.removeEventListener("focusout", clearOnFocusOut);
      root.removeEventListener("click", clearPending);
    };
  }, [root]);

  useLayoutEffect(() => {
    if (!root) return;
    const active = root.ownerDocument.activeElement;
    const keyed = [
      ...root.querySelectorAll<HTMLElement>("[data-focus-key]"),
    ].filter((el) => !isOff(el));
    const named = (keys: string | null) => {
      if (!keys) return null;
      for (const key of keys.trim().split(/\s+/)) {
        if (!key) continue;
        const match = keyed.find(
          (el) => el.getAttribute("data-focus-key") === key,
        );
        if (match) return match;
      }
      return null;
    };

    const deferred = pending.current;
    if (deferred) {
      if (active !== root) {
        pending.current = null;
      } else {
        const ready = named(deferred.key) ?? named(deferred.then);
        if (ready) {
          pending.current = null;
          ready.focus({ preventScroll: true });
          return;
        }
      }
    }

    const lost = last.current;
    if (!lost) return;
    if (handoff.current === lost.el) return;
    const off = isOff(lost.el);
    const gone =
      !lost.el.isConnected ||
      lost.el.matches(":disabled") ||
      (off && !lost.off);
    const stranded =
      !active || active === root.ownerDocument.body || active === lost.el;
    if (!gone || !stranded) {
      lost.off = off;
      return;
    }
    last.current = null;
    const byKey = named(lost.key) ?? named(lost.then);
    if (byKey) return byKey.focus({ preventScroll: true });
    const list = lost.list
      ? ([...root.querySelectorAll("[data-focus-list]")].find(
          (el) => el.getAttribute("data-focus-list") === lost.list,
        ) ?? null)
      : null;
    const items = list ? [...list.children] : [];
    const near = items[Math.min(lost.index, items.length - 1)];
    const target =
      near?.querySelector<HTMLElement>(FOCUSABLE) ??
      list?.closest("section")?.querySelector<HTMLElement>("button");
    if (target) {
      target.focus({ preventScroll: true });
      return;
    }
    if (lost.key || lost.then) pending.current = lost;
    root.focus({ preventScroll: true });
  });
}
