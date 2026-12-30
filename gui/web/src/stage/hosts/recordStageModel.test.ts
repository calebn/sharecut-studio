import { describe, expect, it, vi } from "vitest";
import {
  HEARING_COPY,
  LOCAL_KEEPER_COPY,
  MIC_RETRY_LABEL,
  RECORD_ROOM_RECONNECTING_COPY,
  takeInputs,
} from "../../record";
import {
  minimalProject,
  recordParticipant,
  recordSnapshot,
} from "../../test/fixtures";
import {
  buildRecordStageNotes,
  hostKept,
  lastClipEndSec,
  targetViewOf,
  trayTakes,
  wireTargetOf,
} from "./recordStageModel";

describe("session target mapping", () => {
  it("reads the server target as the chip's view", () => {
    expect(targetViewOf(undefined, 90)).toEqual({
      kind: "end",
      afterSec: 90,
      empty: false,
    });
    expect(targetViewOf(undefined, undefined, true)).toEqual({
      kind: "end",
      afterSec: undefined,
      empty: true,
    });
    expect(targetViewOf({ kind: "start" }, 90)).toEqual({ kind: "start" });
    expect(targetViewOf({ kind: "insert", at_sec: 5 }, 90)).toEqual({
      kind: "insert",
      atSec: 5,
    });
    expect(
      targetViewOf(
        { kind: "replace", from_sec: 1, to_sec: 2, track_ids: ["a"] },
        90,
      ),
    ).toEqual({ kind: "replace", fromSec: 1, toSec: 2 });
  });

  it("writes the pick as the SetTarget payload", () => {
    expect(wireTargetOf({ kind: "end", afterSec: 90 }, [])).toEqual({
      kind: "end",
    });
    expect(wireTargetOf({ kind: "insert", atSec: 5 }, [])).toEqual({
      kind: "insert",
      at_sec: 5,
    });
    expect(
      wireTargetOf({ kind: "replace", fromSec: 1, toSec: 2 }, ["a", "b"]),
    ).toEqual({
      kind: "replace",
      from_sec: 1,
      to_sec: 2,
      track_ids: ["a", "b"],
    });
  });

  it("finds no end on an empty timeline", () => {
    expect(lastClipEndSec(null)).toBeUndefined();
    expect(lastClipEndSec(minimalProject())).toBeUndefined();
  });
});

describe("trayTakes", () => {
  const stopped = recordSnapshot({
    state: "stopped",
    take_index: 0,
    participants: [
      {
        ...recordParticipant({ participant_id: "p_g", display_name: "Bo" }),
        consented_wall_ms: 0,
      },
    ],
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "t",
        stopped_wall_ms: 60_000,
        pauses: [],
        consented_participant_ids: ["p_g"],
        segment_reports: { p_g: 0 },
      },
    ],
  });

  it("shows a person who recorded nothing as not recorded on their device", () => {
    expect(
      trayTakes(takeInputs(stopped), stopped, [])[0]?.people[0]?.line,
    ).toEqual({ kind: "not-recorded", theirs: true });
  });

  it("shows a person with a hole in their take as kept in part", () => {
    const rows = [
      {
        participant_id: "p_g",
        take_index: 0,
        segment_index: 0,
        acked_parts: [],
        file_ack: true,
        byte_length: 44 + 96 * 30_000,
        join_offset_ms: 0,
      },
    ];
    const snap = {
      ...stopped,
      takes: [{ ...stopped.takes?.[0], segment_reports: { p_g: 1 } }],
    } as typeof stopped;
    expect(
      trayTakes(takeInputs(snap, rows), snap, rows)[0]?.people[0]?.line,
    ).toEqual({
      kind: "partly-saved",
      keptSec: 30,
      takeSec: 60,
      theirs: true,
    });
  });
});

describe("hostKept", () => {
  const person = (status: "saved" | "partly-saved", takeSec: number) => ({
    id: "p_host",
    name: "Hana",
    status,
    ...(status === "partly-saved"
      ? { coverage: { keptSec: 41, takeSec } }
      : {}),
  });
  const take = (
    n: number,
    open: boolean,
    people: ReturnType<typeof person>[],
  ) => ({
    take: n,
    takeIndex: n - 1,
    lengthSec: 60,
    open,
    landed: false,
    people,
  });

  it("is the host's own kept time on the latest finished take", () => {
    expect(
      hostKept([
        take(1, false, [person("partly-saved", 50)]),
        take(2, false, [person("partly-saved", 60)]),
      ]),
    ).toEqual({ keptSec: 41, takeSec: 60 });
  });

  it("is null when the host's latest take is whole or still open", () => {
    expect(hostKept([take(1, false, [person("saved", 60)])])).toBeNull();
    expect(hostKept([take(1, true, [person("partly-saved", 60)])])).toBeNull();
    expect(hostKept([])).toBeNull();
  });
});

describe("buildRecordStageNotes", () => {
  it("builds visible notices and screen-reader notes including mic retry and gone-guest dismiss", () => {
    const onRetryMic = vi.fn();
    const dismiss = vi.fn();
    const setHovered = vi.fn();
    const setFocused = vi.fn();
    const { notices, srNotes } = buildRecordStageNotes({
      snapshot: null,
      takeAnnouncement: {
        line: { text: "Recording paused", seq: 3 },
        deviceLine: true,
      },
      hearing: true,
      lookingInAnnouncement: { seq: 1, text: "Guest looking in" },
      rosterAnnouncement: { seq: 2, text: "Bo left" },
      offline: true,
      reconnectCopy: "Reconnected",
      micCopy: "Mic disconnected",
      micFailed: true,
      micLost: false,
      micError: "Mic error",
      micStatus: "error",
      doneNotice: "Take saved",
      onRetryMic,
      goneGuests: {
        notices: [
          {
            key: "k1",
            participantId: "p_g",
            name: "Bo",
            reason: "left",
            text: "Bo left",
          },
        ],
        ownedLeftTexts: new Set(["Bo left"]),
        dismiss,
        setHovered,
        setFocused,
      },
      arrivals: [],
    });

    expect(srNotes).toEqual([
      { key: LOCAL_KEEPER_COPY, text: LOCAL_KEEPER_COPY },
      { key: "take-3", text: "Recording paused" },
      { key: HEARING_COPY, text: HEARING_COPY },
      { key: "looking-in-1", text: "Guest looking in" },
    ]);
    expect(notices.map((n) => n.text)).toEqual([
      RECORD_ROOM_RECONNECTING_COPY,
      "Reconnected",
      "Mic disconnected",
      "Mic error",
      "Take saved",
      "Bo left",
    ]);
    expect(notices[2]?.action?.label).toBe(MIC_RETRY_LABEL);
    notices[2]?.action?.onClick();
    expect(onRetryMic).toHaveBeenCalledOnce();
    notices[5]?.action?.onClick();
    notices[5]?.onHoverChange?.(true);
    notices[5]?.onFocusChange?.(true);
    expect(dismiss).toHaveBeenCalledWith("k1");
    expect(setHovered).toHaveBeenCalledWith("k1", true);
    expect(setFocused).toHaveBeenCalledWith("k1", true);
  });
});
