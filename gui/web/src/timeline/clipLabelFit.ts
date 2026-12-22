import { DEFAULT_REM_PX } from "../system/rulerMath";
import { rootFontPx } from "../ui/rootFont";

/** Approximate width of one clip-label character (micro type) and the block's inline padding, in px at the default root font size; both are rem-sized. */
const CHAR_PX = 6;
const PADDING_PX = 24;

/**
 * The label a clip block draws. A clip that touches a neighbour has a seam
 * mark at that edge; a label the block is too narrow to hold would be cut to a
 * stub ("r…") beside it, so it falls back to the speaker's name alone, and to
 * nothing when that does not fit either (the track header names the speaker).
 */
export function fittedClipLabel(
  label: string,
  speaker: string,
  width: number,
  seamAtEdge: boolean,
): string {
  if (!seamAtEdge) return label;
  const scale = rootFontPx() / DEFAULT_REM_PX;
  const fits = (text: string) =>
    (text.length * CHAR_PX + PADDING_PX) * scale <= width;
  if (fits(label)) return label;
  return label && fits(speaker) ? speaker : "";
}
