import type { RecordSessionSummary } from "../../record";
import type { SessionVideo } from "../../types/api.generated";

export const LIVE_VIDEO_SESSION_ID = "rec_live";

export const video = (over: Partial<SessionVideo> = {}): SessionVideo => ({
  saved_sec: 0,
  arriving_sec: 0,
  sending_sec: 0,
  held: [],
  not_agreed_sec: 0,
  unfinished_sec: 0,
  failed_sec: 0,
  unused: [],
  refused: [],
  ...over,
});

export const NOTHING = null;

export const person = (
  name: string,
  sent: SessionVideo | null,
): RecordSessionSummary["participants"][number] => ({
  participant_id: `p_${name.toLowerCase()}`,
  display_name: name,
  role: "guest",
  track_id: null,
  recovery_status: "received",
  missing_takes: [],
  landed_takes: [],
  land_failed_takes: [],
  conflict_reason: null,
  recovery_link: null,
  video: sent,
});

export const liveVideoFeed = (
  participants: RecordSessionSummary["participants"],
  over: Partial<RecordSessionSummary> = {},
  sessionId: string = LIVE_VIDEO_SESSION_ID,
): RecordSessionSummary[] => [
  {
    session_id: sessionId,
    number: 2,
    planned_number: 2,
    name: null,
    state: "open",
    target_kind: "end",
    video_status: "ok",
    takes: [{ take_index: 0, recording_ms: 600_000 }],
    participants,
    landed: false,
    ended_at: null,
    ...over,
  },
];
