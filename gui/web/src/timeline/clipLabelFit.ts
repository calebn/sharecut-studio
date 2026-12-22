import { DEFAULT_REM_PX } from "../system/rulerMath";
import { rootFontPx } from "../ui/rootFont";

/** Approximate width of one clip-label character (micro type) and the block's inline padding, in px at the default root font size; both are rem-sized. */
const CHAR_PX = 6;
const PADDING_PX = 24;

/**
 * The label a clip block draws. A clip that touches a neighbour has a seam
 * mark at that edge; a label the block is too narrow to hold would be cut to a
 * stub ("r…") beside it, so the label goes and the track header names the
 * speaker instead.
 */
export function fittedClipLabel(
  label: string,
  width: number,
  seamAtEdge: boolean,
): string {
  if (!seamAtEdge) return label;
  const scale = rootFontPx() / DEFAULT_REM_PX;
  return (label.length * CHAR_PX + PADDING_PX) * scale <= width ? label : "";
}
