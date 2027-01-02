import type { RecordSnapshot } from "../record/types";
import { recordSnapshot } from "./fixtures";

const TAKE_START = 1_700_000_000_000;

/** What the room says `saidMs` after the start of its take, for `KeeperSession.hear`. */
export function roomWord(
  sessionId: string,
  saidMs: number,
  {
    pauses = [],
    stopMs = null,
  }: {
    /** Pause and Resume, in ms after the start of the take. */
    pauses?: [pauseMs: number, resumeMs: number | null][];
    stopMs?: number | null;
  } = {},
): RecordSnapshot {
  return recordSnapshot({
    session_id: sessionId,
    server_time_ns: (TAKE_START + saidMs) * 1e6,
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: TAKE_START,
        session_start_iso: "",
        stopped_wall_ms: stopMs === null ? null : TAKE_START + stopMs,
        pauses: pauses.map(([pauseMs, resumeMs], seq) => ({
          seq,
          pause_wall_ms: TAKE_START + pauseMs,
          resume_wall_ms: resumeMs === null ? null : TAKE_START + resumeMs,
        })),
        consented_participant_ids: [
          "p_g",
          "p_guest",
          "p_host",
          "p",
          "p_0a1b2c3d",
        ],
      },
    ],
  });
}
