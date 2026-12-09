import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { stopsOf } from "../commands/itemStops";

function focusOwnerItem(from: HTMLElement): boolean {
  const item = stopsOf(from)[0];
  if (!item || item === from) return false;
  item.focus();
  return true;
}

export function returnFocusOnEscape(
  event: ReactKeyboardEvent<HTMLElement>,
): void {
  if (event.key !== "Escape") return;
  if (focusOwnerItem(event.currentTarget)) {
    event.preventDefault();
    event.stopPropagation();
  }
}

export function ariaDescription(text: string): { "aria-description": string } {
  return { "aria-description": text };
}

export const LANE_ITEM_HINT =
  "Press ] for its handles, Up or Down for other lanes, PageDown for ten items later.";
