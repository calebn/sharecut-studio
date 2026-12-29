/**
 * Session clipboard for structural copy/cut/paste (same-track, time-only paste).
 * Not the OS clipboard — Correct-mode text fields keep native copy/paste.
 */

import type { CopiedLevels } from "../types/documentCommands.generated";
import type { ClipMuteRegion, ClipRow, FadeCurve } from "../types/project";

/** Relative clip extract captured at copy/cut time (survives ripple-delete). */
export type ClipboardExtract = {
  track_id: string;
  source_start: number;
  source_end: number;
  /** Offset within the copied span (0 = start of range). */
  relative_timeline_start: number;
  source_id?: string | null;
  fade_in_ms?: number;
  fade_out_ms?: number;
  fade_in_curve?: FadeCurve;
  fade_out_curve?: FadeCurve;
  gain_db?: number;
  join_in_mode?: string;
  auto_reduction?: boolean;
  mute_regions?: ClipMuteRegion[];
  /** The clip's timing corrections and clock drift inside the copied span. */
  timing?: Pick<NonNullable<ClipRow["timing"]>, "steps" | "drift_ppm">;
};

export type ClipboardPayload = {
  timelineStart: number;
  timelineEnd: number;
  mode: "copy" | "cut";
  /** When set, only these tracks; omit/empty = all dialogue in range (backend default). */
  trackIds?: string[];
  /** Plain text of selected words (optional external convenience). */
  plainText?: string;
  /** Clip extracts for paste after cut (and robust copy paste). */
  extracts: ClipboardExtract[];
  /** Set for several picked clips: when each of them plays, from the start of the copy. */
  clipSpans?: { track_id: string; start: number; end: number }[];
  /** The volume curves of the copied tracks, for the paste to lay down with the clips. */
  levels?: CopiedLevels;
};

let payload: ClipboardPayload | null = null;

export function getClipboard(): ClipboardPayload | null {
  return payload;
}

export function setClipboard(next: ClipboardPayload | null): void {
  if (
    next != null &&
    !(
      Number.isFinite(next.timelineStart) &&
      Number.isFinite(next.timelineEnd) &&
      next.timelineEnd > next.timelineStart &&
      (next.mode === "copy" || next.mode === "cut")
    )
  ) {
    payload = null;
    return;
  }
  payload = next;
}

export function clearClipboard(): void {
  payload = null;
}

/** Test helper. */
export function _resetClipboardForTests(): void {
  payload = null;
}
