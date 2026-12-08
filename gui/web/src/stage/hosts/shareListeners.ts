import { type MutableRefObject, useEffect, useLayoutEffect } from "react";
import type { ShareCopiedKey } from "../../stages/deliver/shareLogic";
import type { HostShareRow } from "../../types/shares";
import { isValidFocusTarget } from "../../ui/focusTarget";
import type { Ending } from "./shareVisit";

export type EndFocus = {
  target: Ending;
  heading: HTMLElement;
  trigger: Element | null;
  fallback: HTMLElement | null;
};

/** Once the ended link or room leaves the list, puts focus on the heading if it was lost. */
export function useEndFocusReturn(
  endFocus: MutableRefObject<EndFocus | null>,
  rows: readonly HostShareRow[],
) {
  useLayoutEffect(() => {
    const end = endFocus.current;
    if (!end) return;
    if (!isValidFocusTarget(end.heading)) {
      endFocus.current = null;
      return;
    }
    if (
      rows.some(
        (row) =>
          row.usable &&
          (end.target.kind === "link"
            ? row.token === end.target.token
            : row.session_id === end.target.sessionId),
      )
    ) {
      return;
    }
    endFocus.current = null;
    const active = document.activeElement;
    if (
      active === end.trigger ||
      active === document.body ||
      active === end.fallback
    )
      end.heading.focus({ preventScroll: true });
  }, [endFocus, rows]);
}

/** Calls `copied` when the person copies the whole selected link by hand. */
export function useWholeLinkCopy(
  blockedKey: ShareCopiedKey | null,
  copied: (key: ShareCopiedKey) => void,
) {
  useEffect(() => {
    if (!blockedKey) return;
    const onCopy = () => {
      const selection = window.getSelection();
      if (
        !selection ||
        selection.isCollapsed ||
        !selection.anchorNode ||
        !selection.focusNode
      )
        return;
      const { anchorNode, focusNode } = selection;
      const picked = selection.toString().trim();
      const whole = Array.from(
        document.querySelectorAll(".sys-link-text[data-selected]"),
      ).some(
        (link) =>
          link.contains(anchorNode) &&
          link.contains(focusNode) &&
          picked === (link.textContent ?? "").trim(),
      );
      if (whole) copied(blockedKey);
    };
    document.addEventListener("copy", onCopy);
    return () => document.removeEventListener("copy", onCopy);
  }, [blockedKey, copied]);
}
