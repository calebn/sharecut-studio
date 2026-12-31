import type { ClipRow, TrackView } from "../../types/project";
import {
  type SplitSpeakersPreviewResult,
  splitSpeakersBlocker,
} from "../../utils/speakerSplit";
import { parseTimecode } from "../../utils/time";

export const MIN_SPLIT_SPEAKERS = 2;
export const MAX_SPLIT_SPEAKERS = 8;
export const MAX_SPEAKER_NAME_LENGTH = 80;

export type SpeakerDraftRow = {
  name: string;
  sampleFrom: string;
  sampleTo: string;
};

export type ResolvedSpeakerDraft = {
  names: string[] | null;
  enrollment: Record<string, Array<[number, number]>> | null;
  rowErrors: Readonly<Record<number, string>>;
  hasError: boolean;
  /** True when at least one row entered both sample bounds cleanly. */
  hasValidSample: boolean;
};

export function isTrackSplittable(
  track: TrackView,
  mayManage: boolean,
): boolean {
  return (
    Boolean(track.has_source_audio ?? track.media_path) &&
    splitSpeakersBlocker(track, mayManage) === null
  );
}

export function splittableTracksOf(
  tracks: readonly TrackView[],
  mayManage: boolean,
): TrackView[] {
  return tracks.filter((track) => isTrackSplittable(track, mayManage));
}

/**
 * Parses required integer speaker count (2..8). Never defaults or infers from audio.
 */
export function parseSpeakerCountInput(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number.parseInt(trimmed, 10);
  if (
    !Number.isInteger(parsed) ||
    parsed < MIN_SPLIT_SPEAKERS ||
    parsed > MAX_SPLIT_SPEAKERS
  ) {
    return null;
  }
  return parsed;
}

export function defaultSpeakerName(index: number): string {
  return `Speaker ${index + 1}`;
}

export function syncSpeakerDraftRows(
  current: readonly SpeakerDraftRow[],
  count: number,
): SpeakerDraftRow[] {
  return Array.from({ length: count }, (_, index) => {
    const existing = current[index];
    return existing ?? { name: "", sampleFrom: "", sampleTo: "" };
  });
}

export function resolveSplitDraft(
  rows: readonly SpeakerDraftRow[],
  durationSec: number | null | undefined,
): ResolvedSpeakerDraft {
  const rowErrors: Record<number, string> = {};
  const resolvedNames = rows.map((row, index) => {
    const custom = row.name.trim();
    return custom || defaultSpeakerName(index);
  });
  const seen = new Map<string, number>();
  resolvedNames.forEach((name, index) => {
    const first = seen.get(name);
    if (first !== undefined) {
      rowErrors[index] = `Another voice is already named "${name}".`;
    } else {
      seen.set(name, index);
    }
  });

  const enrollment: Record<string, Array<[number, number]>> = {};
  let hasEnrollment = false;
  rows.forEach((row, index) => {
    const fromSet = row.sampleFrom.trim() !== "";
    const toSet = row.sampleTo.trim() !== "";
    if (!fromSet && !toSet) return;
    if (!fromSet || !toSet) {
      rowErrors[index] ??= "Enter both From and To times, or clear both.";
      return;
    }
    const start = parseTimecode(row.sampleFrom);
    const end = parseTimecode(row.sampleTo);
    if (start === null || end === null) {
      rowErrors[index] ??= "Use seconds (5) or mm:ss (0:05) for sample times.";
      return;
    }
    if (end <= start) {
      rowErrors[index] ??= "Sample end must be after start.";
      return;
    }
    if (
      durationSec != null &&
      Number.isFinite(durationSec) &&
      end > durationSec + 0.05
    ) {
      rowErrors[index] ??= "Sample goes past the end of this recording.";
      return;
    }
    hasEnrollment = true;
    enrollment[resolvedNames[index]!] = [[start, end]];
  });

  const hasCustomName = rows.some((row) => row.name.trim() !== "");
  return {
    names: hasCustomName || hasEnrollment ? resolvedNames : null,
    enrollment: hasEnrollment ? enrollment : null,
    rowErrors,
    hasError: Object.keys(rowErrors).length > 0,
    hasValidSample: hasEnrollment && Object.keys(rowErrors).length === 0,
  };
}

/** Maps a source-second range onto the track's first overlapping timeline span. */
export function mapSourceSpanToTimeline(
  clips: readonly ClipRow[],
  startSec: number,
  endSec: number,
): { start: number; end: number } | null {
  if (!(endSec > startSec)) return null;
  for (const clip of clips) {
    const overlapStart = Math.max(startSec, clip.source_start);
    const overlapEnd = Math.min(endSec, clip.source_end);
    if (overlapEnd > overlapStart) {
      return {
        start: clip.timeline_start + (overlapStart - clip.source_start),
        end: clip.timeline_start + (overlapEnd - clip.source_start),
      };
    }
  }
  return null;
}

/** What a preview was heard with. A name only labels a voice, so it is left out. */
export function splitDraftSignature(
  trackId: string,
  speakerCount: number | null,
  names: readonly string[] | null,
  enrollment: Readonly<Record<string, ReadonlyArray<[number, number]>>> | null,
): string {
  const samples = Object.entries(enrollment ?? {})
    .map(([name, spans]) => ({ voice: names?.indexOf(name) ?? -1, spans }))
    .sort((a, b) => a.voice - b.voice);
  return JSON.stringify({ trackId, speakerCount, samples });
}

/** `preview` with the names that its voices have in the draft now. */
export function namedPreview(
  preview: SplitSpeakersPreviewResult,
  names: readonly string[] | null,
): SplitSpeakersPreviewResult {
  const named = new Map(
    preview.speakers.map((speaker, index) => [
      speaker,
      names ? (names[index] ?? speaker) : defaultSpeakerName(index),
    ]),
  );
  const nameOf = (speaker: string) => named.get(speaker) ?? speaker;
  return {
    ...preview,
    speakers: preview.speakers.map(nameOf),
    seconds_by_speaker: Object.fromEntries(
      Object.entries(preview.seconds_by_speaker).map(([speaker, seconds]) => [
        nameOf(speaker),
        seconds,
      ]),
    ),
    turn_details: preview.turn_details.map((turn) => ({
      ...turn,
      speakers: turn.speakers.map(nameOf),
    })),
    voice_clips: preview.voice_clips.map((clip) => ({
      ...clip,
      speaker: nameOf(clip.speaker),
    })),
  };
}
