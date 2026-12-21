import type { TrackView } from "../types/project";

export type VideoIngestTrackOption = {
  readonly id: string;
  readonly label: string;
  readonly speaker: string;
};

/** Returns true if `value` contains any C0/C1 ASCII/Unicode control character. */
function hasControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code === undefined || code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      return true;
    }
  }
  return false;
}

/** Strip C0/C1 control characters and collapse whitespace without control-regex. */
function scrubControlChars(value: string | null | undefined): string {
  if (typeof value !== "string") return "";
  let out = "";
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code === undefined || code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      out += " ";
    } else {
      out += ch;
    }
  }
  return out.trim().replace(/\s+/g, " ");
}

/**
 * Derive deduplicated dialogue-only track options (`track.role === "dialogue"`, matching
 * backend `video_ingest.py:_dialogue_track`), excluding music/sfx/intro/outro tracks and
 * resolving human labels (`speaker` or `label` or `id`).
 */
export function extractDialogueTrackOptions(
  tracks: readonly TrackView[] | null | undefined,
): readonly VideoIngestTrackOption[] {
  if (!tracks || tracks.length === 0) return [];

  const seen = new Set<string>();
  const options: VideoIngestTrackOption[] = [];
  for (const track of tracks) {
    if (track.role !== "dialogue") continue;
    if (typeof track.id !== "string") continue;
    const id = track.id.trim();
    if (!id || hasControlChars(id) || seen.has(id)) continue;
    seen.add(id);
    const speaker = scrubControlChars(track.speaker);
    const label = speaker || scrubControlChars(track.label) || id;
    options.push({ id, label, speaker });
  }
  return options;
}

/** Resolve a camera's `follows_track_id` to its dialogue track display label, falling back cleanly. */
export function resolveTrackDisplayName(
  trackId: string,
  options?: readonly VideoIngestTrackOption[],
): string {
  const cleanId = trackId.trim();
  if (!cleanId) return trackId;
  const match = options?.find((opt) => opt.id === cleanId);
  return match ? match.label : trackId;
}
