import type { SystemIconName } from "../../system/icons";

/** The kinds of object a press can land on: Edit's own vocabulary, mapped by the host from its hits. */
export type ChooserKind =
  | "clip"
  | "trim-start"
  | "trim-end"
  | "fade-in"
  | "fade-out"
  | "seam"
  | "applied-mute"
  | "comment"
  | "suggestion"
  | "envelope-point"
  | "chapter"
  | "social-clip"
  | "word";

/** The attribute the host reads to find the chip under a sliding finger. */
export const TARGET_ID_ATTR = "data-target-id";
export const CHOOSER_CONTROL_ATTR = "data-chooser-control";

/**
 * One icon per kind. The trim arrows are `SessionTargetChip`'s start and end
 * edge pair, and `fade` doubles as the join-mode Fade glyph.
 */
export const KIND_ICONS: Record<ChooserKind, SystemIconName> = {
  clip: "audio-waveform",
  "trim-start": "arrow-left-to-line",
  "trim-end": "arrow-right-to-line",
  "fade-in": "fade-in",
  "fade-out": "fade",
  seam: "blend",
  "applied-mute": "volume-x",
  comment: "message-square",
  suggestion: "wand-sparkles",
  "envelope-point": "spline",
  chapter: "flag",
  "social-clip": "brackets",
  word: "text-cursor-input",
};

export const KIND_NAMES: Record<ChooserKind, string> = {
  clip: "Clip",
  "trim-start": "Trim start",
  "trim-end": "Trim end",
  "fade-in": "Fade in",
  "fade-out": "Fade out",
  seam: "Seam",
  "applied-mute": "Automatic mute",
  comment: "Comment",
  suggestion: "Suggestion",
  "envelope-point": "Envelope point",
  chapter: "Chapter",
  "social-clip": "Social clip",
  word: "Word",
};
