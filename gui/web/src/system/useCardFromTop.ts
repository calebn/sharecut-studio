import { type RefObject, useLayoutEffect, useRef } from "react";
import { revealTop } from "./dragScroll";

/**
 * Opens each next Decision card inside *root* at its top. The pane around it keeps its
 * scroll, so the card would open where the last one was left.
 */
export function useCardFromTop(
  root: RefObject<Element | null>,
  enabled: boolean,
  id: string | undefined,
): void {
  const shownId = useRef(id);
  useLayoutEffect(() => {
    if (shownId.current === id) return;
    shownId.current = id;
    const card = enabled && root.current?.querySelector(".sys-decision");
    if (card) revealTop(card);
  }, [root, enabled, id]);
}
