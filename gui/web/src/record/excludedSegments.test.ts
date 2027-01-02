import { describe, expect, it } from "vitest";
import { recordSnapshot } from "../test/fixtures";
import { held, me, remoteRow, upload } from "../test/guestRoomFixtures";
import { endRoomReadiness } from "./endRoom";
import { ownTakeOutcome, serverTake } from "./guestTakeOutcome";
import { hostRoomPhase } from "./hostRoomPhase";
import {
  ownTakeSaveLine,
  type SegmentAckRow,
  segmentCoverage,
} from "./saveStatus";
import { takeInputs } from "./takeInputs";
import type { TakeState } from "./types";

const take = (count: number, excluded?: number[]): TakeState => ({
  take_index: 0,
  session_start_wall_ms: 0,
  stopped_wall_ms: 60_000,
  session_start_iso: "",
  pauses: [],
  consented_participant_ids: [me.participant_id],
  segment_reports: { p_g: count },
  ...(excluded ? { excluded_segments: { p_g: excluded } } : {}),
});
function room(state: TakeState, rows: SegmentAckRow[]) {
  const snapshot = recordSnapshot({
    participants: [me],
    takes: [state],
    state: "stopped",
    take_index: 0,
  });
  return {
    host: hostRoomPhase(snapshot, { segments: rows }).kind,
    guest: ownTakeOutcome({
      snapshot,
      me,
      upload: upload({ remote: rows }),
      local: held([]),
      captureSettled: true,
      accessEnded: false,
    })?.kind,
    end: endRoomReadiness(snapshot, rows, {
      fetchedAfterStop: true,
      hostKeeper: { settled: true, error: null },
      unsaved: { takes: 0, stalled: 0, saving: 0 },
    }).status,
    tray: takeInputs(snapshot, rows)[0]?.people[0]?.status,
  };
}
const row = remoteRow(0, { segment_index: 1, landed: true });
const saved = { host: "saved", guest: "saved", end: "ready", tray: "saved" };
describe("excluded segment accounting", () => {
  it("settles a participant without reporting a saved file when every index is excluded", () => {
    expect(room(take(2, [1, 0, 1]), [])).toEqual({
      host: "incomplete",
      guest: "not-recorded",
      end: "ready",
      tray: "not-recorded",
    });
    expect(segmentCoverage([], 2, [1, 0])).toMatchObject({
      complete: true,
      fileAck: false,
      landed: false,
    });
  });
  it("only waits for actual uploads before and after exclusions", () => {
    expect(room(take(3, [2, 0]), [row])).toEqual(saved);
    expect(
      ownTakeSaveLine(
        [
          {
            segment: 1,
            take: 0,
            state: "saved",
            chunks: null,
            landFailed: false,
          },
        ],
        3,
        [2, 0],
      ),
    ).toEqual({ kind: "saved" });
    expect(
      room(take(3, [2, 0]), [{ ...row, landed: false, file_ack: false }]),
    ).toMatchObject({ host: "saving", end: "waiting", tray: "saving" });
  });
  it("does not count duplicates, malformed or missing exclusions against other indices", () => {
    for (const excluded of [undefined, [2, 2], [-1, 2], [0.5, 2], [2, 3]]) {
      expect(room(take(3, excluded), [row])).toEqual({
        host: "saving",
        guest: "saving",
        end: "waiting",
        tray: "saving-indeterminate",
      });
    }
  });
  it("waits for missing resumed audio when a marker precedes a guest report", () => {
    const resumed = {
      ...take(1, [0]),
      segment_reports: {},
      pauses: [{ seq: 0, pause_wall_ms: 2000, resume_wall_ms: 3000 }],
    };
    expect(room(resumed, [])).toMatchObject({
      host: "saving",
      guest: "failed",
      end: "waiting",
      tray: "saving-indeterminate",
    });
    expect(room({ ...resumed, segment_reports: { p_g: 1 } }, [])).toMatchObject(
      {
        host: "incomplete",
        guest: "not-recorded",
        end: "ready",
        tray: "not-recorded",
      },
    );
  });
  it("a newer real upload wins over a stale exclusion at the same index", () => {
    expect(room(take(2, [0, 1]), [row])).toEqual(saved);
    const pending = { ...row, file_ack: false, landed: false };
    expect(room(take(2, [0, 1]), [pending])).toMatchObject({
      host: "saving",
      end: "waiting",
      tray: "saving",
    });
    expect(serverTake([pending], take(2, [0, 1]), me)).toEqual({
      kind: "arriving",
      fileAcked: 0,
    });
  });
});
