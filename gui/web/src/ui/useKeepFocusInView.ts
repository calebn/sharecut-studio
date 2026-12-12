import { useCallback, useRef } from "react";
import { useResizeObserver } from "./useResizeObserver";

type Snapshot = { fromEnd: number; focusShown: boolean };

function focusedWithin(host: HTMLElement): HTMLElement | null {
  const focused = document.activeElement;
  return focused instanceof HTMLElement && host.contains(focused)
    ? focused
    : null;
}

function isShown(host: HTMLElement, target: HTMLElement): boolean {
  const box = host.getBoundingClientRect();
  const top = box.top + host.clientTop;
  const rect = target.getBoundingClientRect();
  return rect.top >= top && rect.bottom <= top + host.clientHeight;
}

function isActive(host: HTMLElement, activeScrollHost: boolean): boolean {
  return (
    !activeScrollHost ||
    /^(auto|scroll)$/.test(getComputedStyle(host).overflowY)
  );
}

function snapshotOf(host: HTMLElement): Snapshot {
  const focused = focusedWithin(host);
  return {
    fromEnd: host.scrollHeight - host.clientHeight - host.scrollTop,
    focusShown: focused !== null && isShown(host, focused),
  };
}

/**
 * Keeps the focused control of a scrolling host on screen when the host or
 * its content resizes. A host that was showing it and now is not first keeps its distance
 * from the end, as a clamped resize does, then scrolls the control into view
 * if that is not enough. Opt into activeScrollHost when responsive layouts
 * switch this element between scrolling and non-scrolling; focus snapshots
 * are reset at the switch. Returns a callback ref for the scroller.
 */
export function useKeepFocusInView(
  activeScrollHost = false,
): (node: HTMLElement | null) => (() => void) | undefined {
  const hostRef = useRef<HTMLElement | null>(null);
  const snapshot = useRef<Snapshot>({ fromEnd: 0, focusShown: false });
  const wasActive = useRef(false);

  useResizeObserver(
    () =>
      hostRef.current ? [hostRef.current, ...hostRef.current.children] : null,
    () => {
      const host = hostRef.current;
      if (!host) return;
      const active = isActive(host, activeScrollHost);
      const focused = focusedWithin(host);
      if (
        active &&
        wasActive.current &&
        focused &&
        snapshot.current.focusShown &&
        !isShown(host, focused)
      ) {
        host.scrollTop =
          host.scrollHeight - host.clientHeight - snapshot.current.fromEnd;
        if (!isShown(host, focused)) {
          focused.scrollIntoView?.({ block: "nearest" });
        }
      }
      wasActive.current = active;
      snapshot.current = active
        ? snapshotOf(host)
        : { fromEnd: 0, focusShown: false };
    },
  );

  return useCallback(
    (node: HTMLElement | null) => {
      hostRef.current = node;
      if (!node) return;
      const measure = () => {
        wasActive.current = isActive(node, activeScrollHost);
        snapshot.current = wasActive.current
          ? snapshotOf(node)
          : { fromEnd: 0, focusShown: false };
      };
      measure();
      node.addEventListener("scroll", measure);
      node.addEventListener("focusin", measure);
      return () => {
        hostRef.current = null;
        node.removeEventListener("scroll", measure);
        node.removeEventListener("focusin", measure);
      };
    },
    [activeScrollHost],
  );
}
