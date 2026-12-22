/** Where Edit draws the Script: beside the timeline, below it, or on its own. */
export type EditArrangement = "side" | "stacked" | "phone";

export const SIDE_BY_SIDE_MQ = "(min-width: 62.5rem)";

/** Whether a tablet is wide enough for the Script beside the timeline. */
export function readSideBySide(): boolean {
  return typeof globalThis.matchMedia === "function"
    ? globalThis.matchMedia(SIDE_BY_SIDE_MQ).matches
    : true;
}

export function editArrangement(
  shell: "phone" | "tablet" | "desktop",
  wide = readSideBySide(),
): EditArrangement {
  if (shell === "phone") return "phone";
  return shell === "tablet" && !wide ? "stacked" : "side";
}
