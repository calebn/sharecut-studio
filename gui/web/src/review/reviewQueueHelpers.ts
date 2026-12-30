import type { ReviewFilter, ReviewItem } from "./reviewQueueModel";

const FILTER_IDS: readonly ReviewFilter[] = [
  "all",
  "suggestions",
  "comments",
  "checks",
];

export function visibleFilterIds(
  canDecide: boolean,
  guest: boolean,
  items: readonly ReviewItem[],
): readonly ReviewFilter[] {
  return FILTER_IDS.filter((id) =>
    id === "checks"
      ? canDecide && !guest
      : canDecide ||
        id !== "suggestions" ||
        items.some((i) => i.kind === "suggestion"),
  );
}

/** Focus fell back to the page or a container once its element left, rather than moved on. */
export const focusFellBack = (active: Element | null): boolean =>
  !active ||
  active === document.body ||
  (active instanceof HTMLElement &&
    active.tabIndex < 0 &&
    !active.matches("input, select, textarea, [contenteditable]"));

/** The screen-reader count of a one-kind guest queue: "2 suggestions" when every row is one, else comments. */
export function quietNoun(items: readonly ReviewItem[]): string {
  const noun =
    items.length > 0 && items.every((item) => item.kind === "suggestion")
      ? "suggestion"
      : "comment";
  return items.length === 1 ? noun : `${noun}s`;
}
