import type {
  ClipRow,
  ExactRangeTarget,
  HistoryEntryId,
  ProjectView,
  TrackView,
} from "../types/project";

/** Why Split speakers cannot run on `track`, or null when it can. */
export function splitSpeakersBlocker(
  track:
    | Pick<TrackView, "media_path" | "role" | "speaker_split_id">
    | undefined,
  canManage: boolean,
): string | null {
  if (!canManage) {
    return "Host-only (not available on review links)";
  }
  if (!track) {
    return "Select a track to split";
  }
  if (track.role !== "dialogue") {
    return "Only a voice track can be split by speaker";
  }
  if (track.speaker_split_id) {
    return "This track is already split by speaker. Merge its speaker tracks or undo the split to split it again.";
  }
  if (!track.media_path) {
    return "Import this track's audio first";
  }
  return null;
}

/** Sibling speaker-split tracks of `trackId`, or none when it is not a split lane. */
export function siblingSplitLanes<
  T extends Pick<TrackView, "id" | "speaker_split_id">,
>(tracks: readonly T[], trackId: string): T[] {
  const track = tracks.find((candidate) => candidate.id === trackId);
  if (!track?.speaker_split_id) {
    return [];
  }
  return tracks.filter(
    (candidate) =>
      candidate.speaker_split_id === track.speaker_split_id &&
      candidate.id !== trackId,
  );
}

/** The id that a split gives the track for what several people say at once. */
const CROSSTALK_TRACK = /_crosstalk(_\d+)?$/;

/** The sibling tracks that `trackId` can be merged into: a speaker's, not the shared crosstalk. */
export function mergeTargetLanes<
  T extends Pick<TrackView, "id" | "speaker_split_id">,
>(tracks: readonly T[], trackId: string): T[] {
  return siblingSplitLanes(tracks, trackId).filter(
    (lane) => !CROSSTALK_TRACK.test(lane.id),
  );
}

const TOUCH_SEC = 1e-4;

/**
 * Whether what a cut left is all the lane has between two parts of a range: a gap or its room
 * tone. Two parts that someone chose apart have more of the recording between them.
 */
function onlyACutBetween(
  clips: readonly ClipRow[],
  before: { end: number },
  after: { start: number },
): boolean {
  const left = clips.find(
    (clip) => Math.abs(clip.timeline_end - before.end) <= TOUCH_SEC,
  );
  const right = clips.find(
    (clip) => Math.abs(clip.timeline_start - after.start) <= TOUCH_SEC,
  );
  if (!left || !right || left.source_id !== right.source_id) return false;
  if (right.source_start < left.source_end - TOUCH_SEC) return false;
  return !clips.some(
    (clip) =>
      clip.source_id === left.source_id &&
      clip.timeline_start >= before.end - TOUCH_SEC &&
      clip.timeline_end <= after.start + TOUCH_SEC &&
      clip.source_end > left.source_end &&
      clip.source_start < right.source_start,
  );
}

/** The one stretch of a split lane that a range covers, with the cuts inside it. */
export function speakerLaneMoveTarget(
  project: ProjectView | null,
  target: ExactRangeTarget | null,
): { fromLaneId: string; interval: { start: number; end: number } } | null {
  if (!project || !target || target.track_ids.length !== 1) return null;
  const fromLaneId = target.track_ids[0]!;
  if (!siblingSplitLanes(project.tracks, fromLaneId).length) return null;
  const first = target.intervals[0];
  const last = target.intervals.at(-1);
  if (!first || !last) return null;
  const joined = target.intervals
    .slice(1)
    .every((part, index) =>
      onlyACutBetween(
        project.clips?.tracks[fromLaneId] ?? [],
        target.intervals[index]!,
        part,
      ),
    );
  if (!joined) return null;
  const interval = { start: first.start, end: last.end };
  if (!(interval.end > interval.start)) return null;
  return { fromLaneId, interval };
}

export type SplitSpeakersLane = {
  track_id: string;
  name: string;
  /** Seconds of the recording this track is silent for, where another speaker talks. */
  muted_sec: number;
};

export type SplitSpeakerReviewSpan = {
  start_s: number;
  end_s: number;
  speakers: string[];
  unsure: boolean;
  overlapping: boolean;
  timeline_spans: Array<{ start_s: number; end_s: number }>;
};

/** `SpeakerService.split_speakers`'s result, as the `split_speakers` job carries it. */
export type SplitSpeakersResult = {
  split_id: string;
  lanes: SplitSpeakersLane[];
  crosstalk_sec: number;
  low_confidence_sec: number;
  review_spans: SplitSpeakerReviewSpan[];
  history_head_id: HistoryEntryId | null;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** Reads a finished job's result; null when it is not a split result. */
export function parseSplitSpeakersResult(
  raw: unknown,
): SplitSpeakersResult | null {
  if (!isRecord(raw) || !Array.isArray(raw.lanes)) {
    return null;
  }
  if (typeof raw.split_id !== "string") return null;
  const lanes = raw.lanes.filter(
    (lane): lane is SplitSpeakersLane =>
      isRecord(lane) &&
      typeof lane.track_id === "string" &&
      typeof lane.name === "string" &&
      typeof lane.muted_sec === "number",
  );
  if (lanes.length < 2) {
    return null;
  }
  const laneIds = new Set(lanes.map((lane) => lane.track_id));
  const reviewSpans = Array.isArray(raw.review_spans)
    ? raw.review_spans.flatMap((span): SplitSpeakerReviewSpan[] => {
        if (
          !isRecord(span) ||
          typeof span.start_s !== "number" ||
          !Number.isFinite(span.start_s) ||
          typeof span.end_s !== "number" ||
          !Number.isFinite(span.end_s) ||
          span.start_s < 0 ||
          span.end_s <= span.start_s ||
          !Array.isArray(span.speakers) ||
          span.speakers.length === 0 ||
          !span.speakers.every(
            (speaker) => typeof speaker === "string" && laneIds.has(speaker),
          ) ||
          typeof span.unsure !== "boolean" ||
          typeof span.overlapping !== "boolean" ||
          (!span.unsure && !span.overlapping) ||
          !Array.isArray(span.timeline_spans)
        ) {
          return [];
        }
        const timelineSpans = span.timeline_spans.flatMap(
          (timelineSpan): Array<{ start_s: number; end_s: number }> =>
            isRecord(timelineSpan) &&
            typeof timelineSpan.start_s === "number" &&
            Number.isFinite(timelineSpan.start_s) &&
            typeof timelineSpan.end_s === "number" &&
            Number.isFinite(timelineSpan.end_s) &&
            timelineSpan.start_s >= 0 &&
            timelineSpan.end_s > timelineSpan.start_s
              ? [{ start_s: timelineSpan.start_s, end_s: timelineSpan.end_s }]
              : [],
        );
        return [
          {
            start_s: span.start_s,
            end_s: span.end_s,
            speakers: span.speakers,
            unsure: span.unsure,
            overlapping: span.overlapping,
            timeline_spans: timelineSpans,
          },
        ];
      })
    : [];
  const head = raw.history_head_id;
  return {
    split_id: raw.split_id,
    lanes,
    crosstalk_sec:
      typeof raw.crosstalk_sec === "number" ? raw.crosstalk_sec : 0,
    low_confidence_sec:
      typeof raw.low_confidence_sec === "number" ? raw.low_confidence_sec : 0,
    review_spans: reviewSpans,
    history_head_id: typeof head === "string" ? (head as HistoryEntryId) : null,
  };
}

export type SplitSpeakersPreviewTurn = {
  start_sec: number;
  end_sec: number;
  speakers: string[];
  confidence: number;
  unsure: boolean;
  overlapping: boolean;
  timeline_spans: Array<{ start_s: number; end_s: number }>;
};

export type SplitSpeakersVoiceClip = {
  speaker: string;
  start_sec: number;
  end_sec: number;
  confidence: number;
  timeline_spans: Array<{ start_s: number; end_s: number }>;
};

/** `SpeakerService.split_speakers(..., dry_run=True)`'s preview payload (#5840). */
export type SplitSpeakersPreviewResult = {
  dry_run: true;
  speakers: string[];
  method: "enroll" | "cluster";
  turns: number;
  seconds_by_speaker: Record<string, number>;
  crosstalk_sec: number;
  low_confidence_sec: number;
  turn_details: SplitSpeakersPreviewTurn[];
  voice_clips: SplitSpeakersVoiceClip[];
};

function parseTimelineSpans(
  raw: unknown,
): Array<{ start_s: number; end_s: number }> {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap(
    (span): Array<{ start_s: number; end_s: number }> =>
      isRecord(span) &&
      typeof span.start_s === "number" &&
      Number.isFinite(span.start_s) &&
      typeof span.end_s === "number" &&
      Number.isFinite(span.end_s) &&
      span.start_s >= 0 &&
      span.end_s > span.start_s
        ? [{ start_s: span.start_s, end_s: span.end_s }]
        : [],
  );
}

/** Reads a finished `dry_run=True` split job's preview; null when malformed. */
export function parseSplitSpeakersPreviewResult(
  raw: unknown,
): SplitSpeakersPreviewResult | null {
  if (!isRecord(raw) || raw.dry_run !== true || !Array.isArray(raw.speakers)) {
    return null;
  }
  const speakers = raw.speakers.filter(
    (name): name is string => typeof name === "string" && name.trim() !== "",
  );
  if (speakers.length < 2 || speakers.length !== raw.speakers.length) {
    return null;
  }
  const secondsBySpeaker: Record<string, number> = {};
  if (isRecord(raw.seconds_by_speaker)) {
    for (const speaker of speakers) {
      const val = raw.seconds_by_speaker[speaker];
      secondsBySpeaker[speaker] =
        typeof val === "number" && Number.isFinite(val) && val >= 0 ? val : 0;
    }
  } else {
    for (const speaker of speakers) secondsBySpeaker[speaker] = 0;
  }
  const turnDetails = Array.isArray(raw.turn_details)
    ? raw.turn_details.flatMap((turn): SplitSpeakersPreviewTurn[] => {
        if (
          !isRecord(turn) ||
          typeof turn.start_sec !== "number" ||
          !Number.isFinite(turn.start_sec) ||
          typeof turn.end_sec !== "number" ||
          !Number.isFinite(turn.end_sec) ||
          turn.start_sec < 0 ||
          turn.end_sec <= turn.start_sec ||
          !Array.isArray(turn.speakers) ||
          turn.speakers.length === 0 ||
          !turn.speakers.every((s) => typeof s === "string") ||
          typeof turn.confidence !== "number" ||
          !Number.isFinite(turn.confidence) ||
          typeof turn.unsure !== "boolean" ||
          typeof turn.overlapping !== "boolean"
        ) {
          return [];
        }
        return [
          {
            start_sec: turn.start_sec,
            end_sec: turn.end_sec,
            speakers: turn.speakers,
            confidence: turn.confidence,
            unsure: turn.unsure,
            overlapping: turn.overlapping,
            timeline_spans: parseTimelineSpans(turn.timeline_spans),
          },
        ];
      })
    : [];
  const voiceClips = Array.isArray(raw.voice_clips)
    ? raw.voice_clips.flatMap((clip): SplitSpeakersVoiceClip[] => {
        if (
          !isRecord(clip) ||
          typeof clip.speaker !== "string" ||
          typeof clip.start_sec !== "number" ||
          !Number.isFinite(clip.start_sec) ||
          typeof clip.end_sec !== "number" ||
          !Number.isFinite(clip.end_sec) ||
          clip.start_sec < 0 ||
          clip.end_sec <= clip.start_sec ||
          typeof clip.confidence !== "number" ||
          !Number.isFinite(clip.confidence)
        ) {
          return [];
        }
        return [
          {
            speaker: clip.speaker,
            start_sec: clip.start_sec,
            end_sec: clip.end_sec,
            confidence: clip.confidence,
            timeline_spans: parseTimelineSpans(clip.timeline_spans),
          },
        ];
      })
    : [];
  return {
    dry_run: true,
    speakers,
    method: raw.method === "enroll" ? "enroll" : "cluster",
    turns:
      typeof raw.turns === "number" && Number.isFinite(raw.turns)
        ? raw.turns
        : turnDetails.length,
    seconds_by_speaker: secondsBySpeaker,
    crosstalk_sec:
      typeof raw.crosstalk_sec === "number" &&
      Number.isFinite(raw.crosstalk_sec)
        ? raw.crosstalk_sec
        : 0,
    low_confidence_sec:
      typeof raw.low_confidence_sec === "number" &&
      Number.isFinite(raw.low_confidence_sec)
        ? raw.low_confidence_sec
        : 0,
    turn_details: turnDetails,
    voice_clips: voiceClips,
  };
}

export function splitSpeakersDoneCopy(
  result: SplitSpeakersResult,
  trackLabel: string,
): string {
  const names = joinNames(result.lanes.map((lane) => lane.name));
  return `Split ${trackLabel} into ${result.lanes.length} tracks: ${names}.`;
}

function joinNames(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}
