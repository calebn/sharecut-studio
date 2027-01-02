import { describe, expect, it, vi } from "vitest";
import { roomAlertTitle } from "../system/roomAlertModel";
import { roomPillRendering } from "../system/roomPhase";
import { at } from "../test/at";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { hostRoomPhase, takeSaveCounts } from "./hostRoomPhase";
import { noteItems } from "./noteItems";
import { roomAlerts } from "./roomAlerts";
import { roomPeople } from "./roomPeople";
import type { SegmentAckRow } from "./saveStatus";
import { takeInputs } from "./takeInputs";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const guest = recordParticipant({ participant_id: "p_g", display_name: "Bo" });

const row = (over: Partial<SegmentAckRow> = {}): SegmentAckRow => ({
  participant_id: "p_g",
  acked_parts: [],
  take_index: 0,
  segment_index: 0,
  file_ack: true,
  ...over,
});

describe("roomPeople", () => {
  it("shows a guest's level and clip count to the host", () => {
    const snap = recordSnapshot({ participants: [host, guest] });
    const bo = at(
      roomPeople(snap, {
        youId: "p_host",
        peerLevels: { p_g: 0.6 },
        peerClipped: { p_g: 3 },
      }),
      1,
    );
    expect(bo.level).toBe(0.6);
    expect(bo.speaking).toBe(true);
    expect(bo.clipped).toBe(3);
    const quiet = at(
      roomPeople(snap, {
        youId: "p_host",
        peerClipped: { p_g: 0 },
      }),
      1,
    );
    expect(quiet.clipped).toBeUndefined();
  });

  it("is empty without a snapshot", () => {
    expect(roomPeople(null, { youId: null })).toEqual([]);
  });

  it("marks the host as you and carries their meter", () => {
    const people = roomPeople(recordSnapshot({ participants: [host, guest] }), {
      youId: "p_host",
      youLevel: 0.4,
      youSpeaking: true,
      clipped: 2,
    });
    expect(people[0]).toMatchObject({
      role: "host",
      you: true,
      presence: "live",
      level: 0.4,
      speaking: true,
      clipped: 2,
      connection: "good",
    });
    expect(people[1]).toMatchObject({
      presence: "live",
      person: { name: "Bo", colorIndex: 1 },
    });
  });

  it("reads presence from consent and connection and skips removed people", () => {
    const people = roomPeople(
      recordSnapshot({
        state: "lobby",
        participants: [
          host,
          recordParticipant({
            participant_id: "a",
            display_name: "A",
            consented: null,
          }),
          recordParticipant({
            participant_id: "b",
            display_name: "B",
            consented: false,
          }),
          recordParticipant({
            participant_id: "c",
            display_name: "C",
            connected: false,
          }),
          recordParticipant({
            participant_id: "d",
            display_name: "D",
            removed: true,
          }),
        ],
      }),
      { youId: "p_host", dropped: true },
    );
    expect(people.map((p) => p.presence)).toEqual([
      "live",
      "joining",
      "declined",
      "left",
    ]);
    expect(people[0]?.connection).toBe("lost");
  });

  it("reads a guest who has not joined as not in the take once a take runs without them", () => {
    const pending = recordParticipant({
      participant_id: "a",
      display_name: "A",
      consented: null,
    });
    const presence = (state: "lobby" | "recording" | "paused" | "stopped") =>
      roomPeople(recordSnapshot({ state, participants: [host, pending] }), {
        youId: "p_host",
      })[1]?.presence;
    expect(presence("lobby")).toBe("joining");
    expect(presence("stopped")).toBe("joining");
    expect(presence("recording")).toBe("notInTake");
    expect(presence("paused")).toBe("notInTake");
  });

  it("marks who took part from a roster or a consent window, as the server does", () => {
    const take = (extra: Record<string, unknown>) => ({
      take_index: 0,
      session_start_wall_ms: 0,
      session_start_iso: "",
      pauses: [],
      consented_participant_ids: [] as string[],
      ...extra,
    });
    const gone = (id: string) =>
      recordParticipant({
        participant_id: id,
        display_name: id,
        connected: false,
      });
    const people = roomPeople(
      recordSnapshot({
        state: "stopped",
        takes: [
          take({ consented_participant_ids: ["on_roster"] }),
          take({
            take_index: 1,
            consent_windows: {
              declined_mid_take: [{ start_wall_ms: 1, end_wall_ms: 2 }],
              only_declined: [],
            },
          }),
        ] as never,
        participants: [
          host,
          gone("on_roster"),
          gone("declined_mid_take"),
          gone("never"),
          gone("only_declined"),
        ],
      }),
      { youId: "p_host" },
    );
    expect(people.map((p) => [p.id, p.leavesNoTile])).toEqual([
      ["p_host", false],
      ["on_roster", false],
      ["declined_mid_take", false],
      ["never", true],
      ["only_declined", true],
    ]);
  });

  it("leaves no tile for a guest who is gone and never took part, declined or not", () => {
    const ben = (extra: Record<string, unknown>) =>
      recordParticipant({
        participant_id: "p_ben",
        display_name: "Ben",
        ...extra,
      });
    const leaves = (participant: ReturnType<typeof ben>, youId = "p_host") =>
      roomPeople(
        recordSnapshot({ state: "lobby", participants: [host, participant] }),
        { youId },
      ).find((p) => p.id === participant.participant_id)?.leavesNoTile;
    expect(leaves(ben({ connected: false, consented: true }))).toBe(true);
    expect(leaves(ben({ connected: false, consented: false }))).toBe(true);
    expect(leaves(ben({ connected: true, consented: false }))).toBe(false);
    expect(leaves(ben({ connected: false }), "p_ben")).toBe(false);
    expect(leaves({ ...host, connected: false })).toBe(false);
  });

  it("does not wait on a producer's consent", () => {
    const people = roomPeople(
      recordSnapshot({
        participants: [
          host,
          recordParticipant({
            participant_id: "p",
            display_name: "Pat",
            role: "producer",
            consented: null,
            connected: true,
          }),
        ],
      }),
      { youId: "p_host" },
    );
    expect(people[1]?.presence).toBe("live");
  });

  it("passes saving progress by participant", () => {
    const people = roomPeople(recordSnapshot({ participants: [host, guest] }), {
      youId: "p_host",
      saving: { p_g: { done: 1, total: 2 } },
    });
    expect(people[1]?.saving).toEqual({ done: 1, total: 2 });
    expect(people[0]?.saving).toBeNull();
  });
});

describe("hostRoomPhase", () => {
  it("is ready for another take once the latest one is discarded", () => {
    const snap = recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [host, guest],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1_000,
          session_start_iso: "t",
          stopped_wall_ms: 11_000,
          pauses: [],
          consented_participant_ids: ["p_host", "p_g"],
          discarded: true,
        },
      ],
    });
    expect(hostRoomPhase(snap, { segments: [] })).toEqual({ kind: "waiting" });
    expect(takeInputs(snap)).toEqual([]);
  });

  it("waits in an empty lobby", () => {
    expect(hostRoomPhase(null)).toEqual({ kind: "waiting" });
    expect(hostRoomPhase(recordSnapshot({ state: "lobby" }))).toEqual({
      kind: "waiting",
    });
  });

  it("counts down room tone", () => {
    const snap = recordSnapshot({
      state: "lobby",
      room_tone: {
        round: 1,
        requested_wall_ms: 0,
        duration_ms: 3000,
        participant_ids: [],
      },
      countdown_left_ms: 1200,
    });
    expect(hostRoomPhase(snap)).toEqual({ kind: "countdown", secondsLeft: 2 });
    expect(hostRoomPhase(snap, { elapsedSinceSnapshotMs: 300 })).toEqual({
      kind: "countdown",
      secondsLeft: 1,
    });
    expect(hostRoomPhase(snap, { elapsedSinceSnapshotMs: 1200 })).toEqual({
      kind: "waiting",
    });
  });

  it("counts the whole minute down", () => {
    const snap = recordSnapshot({
      state: "lobby",
      room_tone: {
        round: 1,
        requested_wall_ms: 0,
        duration_ms: 60_000,
        participant_ids: [],
      },
      countdown_left_ms: 60_000,
    });
    expect(hostRoomPhase(snap)).toEqual({ kind: "countdown", secondsLeft: 60 });
    expect(hostRoomPhase(snap, { elapsedSinceSnapshotMs: 18_000 })).toEqual({
      kind: "countdown",
      secondsLeft: 42,
    });
  });

  it("ticks the clock while recording and holds it while paused", () => {
    const live = recordSnapshot({
      state: "recording",
      take_index: 1,
      recording_ms: 10_000,
    });
    expect(hostRoomPhase(live, { elapsedSinceSnapshotMs: 2500 })).toEqual({
      kind: "live",
      take: 2,
      clockSec: 12.5,
    });
    expect(
      hostRoomPhase(
        { ...live, state: "paused" },
        { elapsedSinceSnapshotMs: 9 },
      ),
    ).toEqual({ kind: "paused", clockSec: 10 });
  });

  it("keeps the recording clock when the socket drops on air", () => {
    const live = recordSnapshot({
      state: "recording",
      take_index: 0,
      recording_ms: 42_000,
    });
    expect(
      hostRoomPhase(live, { dropped: true, elapsedSinceSnapshotMs: 1000 }),
    ).toEqual({ kind: "reconnecting", paused: false, clockSec: 43 });
  });

  it("a dropped paused take is reconnecting and paused", () => {
    expect(
      hostRoomPhase(recordSnapshot({ state: "paused", recording_ms: 42_000 }), {
        dropped: true,
        elapsedSinceSnapshotMs: 1000,
      }),
    ).toEqual({ kind: "reconnecting", paused: true });
  });

  it("reconnects only while on air", () => {
    expect(
      hostRoomPhase(recordSnapshot({ state: "lobby" }), { dropped: true }),
    ).toEqual({ kind: "waiting" });
  });

  it("waits after stop when there are no takes", () => {
    expect(
      hostRoomPhase(recordSnapshot({ state: "stopped", take_index: 0 })),
    ).toEqual({ kind: "waiting" });
  });

  it("saves, then saved, after stop", () => {
    const snap = recordSnapshot({
      state: "stopped",
      participants: [host, guest],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "t",
          pauses: [],
          consented_participant_ids: ["p_host", "p_g"],
        },
      ],
    });
    const segments = [
      row({ participant_id: "p_host" }),
      row({ file_ack: false }),
    ];
    expect(takeSaveCounts(snap, segments)).toEqual({
      saved: 1,
      partial: 0,
      notRecorded: 0,
      total: 2,
    });
    expect(hostRoomPhase(snap, { segments })).toEqual({
      kind: "saving",
      savedPeople: 1,
      totalPeople: 2,
    });
    expect(
      hostRoomPhase(snap, {
        segments: [row({ participant_id: "p_host" }), row()],
      }),
    ).toEqual({ kind: "saved" });
  });
});

describe("hostRoomPhase with a person who kept part of a take", () => {
  const snap = recordSnapshot({
    state: "stopped",
    participants: [host, guest],
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "t",
        stopped_wall_ms: 60_000,
        pauses: [],
        consented_participant_ids: ["p_host", "p_g"],
        segment_reports: { p_host: 1, p_g: 1 },
      },
    ],
  });
  const whole = row({
    participant_id: "p_host",
    byte_length: 44 + 96 * 60_000,
    join_offset_ms: 0,
  });
  const part = row({ byte_length: 44 + 96 * 40_000, join_offset_ms: 0 });

  it("counts a person with a hole as partial, not saved", () => {
    expect(takeSaveCounts(snap, [whole, part])).toEqual({
      saved: 1,
      partial: 1,
      notRecorded: 0,
      total: 2,
    });
  });

  it("counts a person whose acknowledged rows hold only the header as not recorded", () => {
    expect(takeSaveCounts(snap, [whole, row({ byte_length: 44 })])).toEqual({
      saved: 1,
      partial: 0,
      notRecorded: 1,
      total: 2,
    });
  });

  it("is incomplete, a needs-you pill, once everyone's upload settled and a person kept only part", () => {
    const phase = hostRoomPhase(snap, { segments: [whole, part] });
    expect(phase).toEqual({
      kind: "incomplete",
      savedPeople: 1,
      totalPeople: 2,
      problems: "Bo: part missing",
    });
    expect(roomPillRendering(phase)).toEqual({
      state: "needs-you",
      text: "Saved 1 of 2",
      hint: "Bo: part missing",
    });
  });

  it("reads saved when every person's rows cover the take", () => {
    expect(
      hostRoomPhase(snap, {
        segments: [
          whole,
          row({ byte_length: 44 + 96 * 60_000, join_offset_ms: 0 }),
        ],
      }),
    ).toEqual({ kind: "saved" });
  });
});

describe("hostRoomPhase with a person who recorded nothing", () => {
  const stoppedWith = (reports: Record<string, number>) =>
    recordSnapshot({
      state: "stopped",
      participants: [host, guest],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "t",
          stopped_wall_ms: 60_000,
          pauses: [],
          consented_participant_ids: ["p_host", "p_g"],
          segment_reports: reports,
        },
      ],
    });

  it("is incomplete once everyone else saved and a person reported no segments", () => {
    const snap = stoppedWith({ p_host: 1, p_g: 0 });
    const segments = [row({ participant_id: "p_host" })];
    expect(takeSaveCounts(snap, segments)).toEqual({
      saved: 1,
      partial: 0,
      notRecorded: 1,
      total: 2,
    });
    expect(hostRoomPhase(snap, { segments })).toEqual({
      kind: "incomplete",
      savedPeople: 1,
      totalPeople: 2,
      problems: "Bo: nothing recorded",
    });
  });

  it("reads the incomplete phase as a warning pill, not a saving or saved one", () => {
    expect(
      roomPillRendering({
        kind: "incomplete",
        savedPeople: 1,
        totalPeople: 2,
        problems: "Bo: nothing recorded",
      }),
    ).toEqual({
      state: "needs-you",
      text: "Saved 1 of 2",
      hint: "Bo: nothing recorded",
    });
  });

  it("keeps saving while another person's upload is still arriving", () => {
    const snap = stoppedWith({ p_g: 0 });
    expect(
      hostRoomPhase(snap, {
        segments: [row({ participant_id: "p_host", file_ack: false })],
      }),
    ).toEqual({ kind: "saving", savedPeople: 0, totalPeople: 2 });
  });

  it("is incomplete with nothing saved when nobody recorded", () => {
    expect(
      hostRoomPhase(stoppedWith({ p_host: 0, p_g: 0 }), { segments: [] }),
    ).toEqual({
      kind: "incomplete",
      savedPeople: 0,
      totalPeople: 2,
      problems: "Hana: nothing recorded, Bo: nothing recorded",
    });
  });

  it("does not read a person who has not reported yet as not recorded", () => {
    expect(
      hostRoomPhase(stoppedWith({}), {
        segments: [row({ participant_id: "p_host" })],
      }),
    ).toEqual({ kind: "saving", savedPeople: 1, totalPeople: 2 });
  });

  it("lists connected guests with recovery_pending on the saving phase", () => {
    const snap = stoppedWith({});
    snap.participants[1] = {
      ...snap.participants[1]!,
      connected: true,
      recovery_pending: true,
    };
    expect(
      hostRoomPhase(snap, {
        segments: [row({ participant_id: "p_host" })],
      }),
    ).toEqual({
      kind: "saving",
      savedPeople: 1,
      totalPeople: 2,
      needsFinishNames: ["Bo"],
    });
  });
});

describe("roomAlerts", () => {
  const quiet = {
    state: "recording" as const,
    captureHealth: null,
    keeperError: null,
    micLost: false,
    sinkError: null,
    uploadError: null,
    recoverable: false,
    monitorError: null,
    transportError: null,
    hydrateError: null,
    clipping: false,
    mutedSpeech: false,
  };

  it("is empty when nothing is wrong", () => {
    expect(roomAlerts(quiet)).toEqual([]);
  });

  it("raises Resume saving only for an upload error, never for a saved guest", () => {
    const resumeUpload = vi.fn();
    expect(
      roomAlerts({ ...quiet, uploadError: "offline" }, { resumeUpload }),
    ).toEqual([{ kind: "saving-failed", onAction: resumeUpload }]);
    expect(roomAlerts(quiet, { resumeUpload })).toEqual([]);
  });

  it("raises nothing for a stopped take that carries no error", () => {
    const stale = {
      ...quiet,
      state: "stopped" as const,
      savingUnverified: true,
    };
    expect(roomAlerts(stale)).toEqual([]);
  });

  it("shows the muted alert only for muted speech while on air", () => {
    expect(roomAlerts({ ...quiet, mutedSpeech: true })).toEqual([
      { kind: "muted" },
    ]);
    expect(
      roomAlerts({ ...quiet, state: "paused", mutedSpeech: true }),
    ).toEqual([{ kind: "muted" }]);
    expect(roomAlerts({ ...quiet, mutedSpeech: false })).toEqual([]);
    expect(roomAlerts({ ...quiet, state: "lobby", mutedSpeech: true })).toEqual(
      [],
    );
  });

  it("says why the host's video stopped", () => {
    const message =
      "Your video stopped recording, because it couldn't be saved.";
    const [alert] = roomAlerts({ ...quiet, videoStopped: message });
    expect(alert).toEqual({ kind: "video-stopped", message });
    expect(alert && roomAlertTitle(alert)).toBe(message);
  });

  it("reports mic loss and suppresses no audio under it", () => {
    const retryMic = vi.fn();
    const alerts = roomAlerts(
      { ...quiet, micLost: true, captureHealth: "silent" },
      { retryMic },
    );
    expect(alerts).toEqual([{ kind: "mic-lost", onAction: retryMic }]);
  });

  it("reports a take whose mic never opened, and a lost mic Start waits for", () => {
    const retryMic = vi.fn();
    const missing = { ...quiet, captureHealth: "failed" as const };
    expect(roomAlerts(missing, { retryMic })).toEqual([
      { kind: "mic-missing", onAction: retryMic },
    ]);
    expect(
      roomAlerts({ ...missing, keeperError: "disk" }).map((a) => a.kind),
    ).toEqual(["storage-failed"]);
    expect(roomAlerts({ ...missing, captureHealth: "pending" })).toEqual([]);
    const lobby = { ...quiet, state: "lobby" as const, micLost: true };
    expect(roomAlerts(lobby)).toEqual([]);
    expect(
      roomAlerts({ ...lobby, startNeedsMic: true }).map((a) => a.kind),
    ).toEqual(["mic-lost"]);
  });

  it("reports no audio only while recording", () => {
    expect(
      roomAlerts({ ...quiet, captureHealth: "silent" }).map((a) => a.kind),
    ).toEqual(["no-audio"]);
    expect(
      roomAlerts({
        ...quiet,
        captureHealth: "silent",
        micCheckFailed: true,
      })[0],
    ).toMatchObject({ kind: "no-audio", checkFailed: true });
    expect(
      roomAlerts({ ...quiet, state: "paused", captureHealth: "silent" }),
    ).toEqual([]);
  });

  it("maps storage, upload, recovery, monitor, clipping, muted and generic", () => {
    const kinds = roomAlerts(
      {
        ...quiet,
        sinkError: "disk",
        uploadError: "stalled",
        recoverable: true,
        monitorError: "m",
        clipping: true,
        mutedSpeech: true,
        transportError: "nope",
      },
      { recover: () => undefined },
    );
    expect(kinds.map((a) => a.kind)).toEqual([
      "storage-failed",
      "saving-failed",
      "recovery",
      "monitor-failed",
      "clipping",
      "muted",
      "generic",
    ]);
    expect(kinds.at(-1)).toMatchObject({ message: "nope" });
  });

  it("prefers the sink error action and falls back to the keeper retry", () => {
    const retryStorage = vi.fn();
    const retryKeeper = vi.fn();
    expect(
      roomAlerts(
        { ...quiet, sinkError: "x", keeperError: "y" },
        {
          retryStorage,
          retryKeeper,
        },
      )[0]?.onAction,
    ).toBe(retryStorage);
    expect(
      roomAlerts(
        { ...quiet, keeperError: "y" },
        { retryStorage, retryKeeper },
      )[0]?.onAction,
    ).toBe(retryKeeper);
  });

  it("keeps both local and reported gaps in a single stopped-take alert", () => {
    expect(
      roomAlerts({
        ...quiet,
        state: "stopped",
        incompleteTakes: [0],
        incompleteProblems: "Jon: nothing recorded",
      }),
    ).toEqual([
      {
        kind: "take-incomplete",
        message:
          "Part of your audio is missing from take 1. Jon: nothing recorded",
      },
    ]);
  });

  it("surfaces take-incomplete only when stopped with incomplete problems", () => {
    expect(
      roomAlerts({
        ...quiet,
        state: "stopped",
        incompleteProblems: "Host: nothing recorded",
      }),
    ).toEqual([{ kind: "take-incomplete", message: "Host: nothing recorded" }]);
    expect(
      roomAlerts({
        ...quiet,
        state: "recording",
        incompleteProblems: "Host: nothing recorded",
      }),
    ).toEqual([]);
  });
});

describe("takeInputs", () => {
  const snap = recordSnapshot({
    state: "stopped",
    take_index: 1,
    participants: [host, guest],
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        session_start_iso: "t",
        stopped_wall_ms: 71_000,
        pauses: [{ seq: 0, pause_wall_ms: 11_000, resume_wall_ms: 21_000 }],
        consented_participant_ids: ["p_host", "p_g"],
      },
      {
        take_index: 1,
        session_start_wall_ms: 100_000,
        session_start_iso: "t",
        stopped_wall_ms: 130_000,
        pauses: [],
        consented_participant_ids: ["p_host"],
      },
    ],
  });

  it("is empty without a snapshot", () => {
    expect(takeInputs(null)).toEqual([]);
  });

  it("subtracts pauses from take length and numbers takes from one", () => {
    const out = takeInputs(snap);
    expect(out.map((t) => [t.take, t.lengthSec, t.open])).toEqual([
      [1, 60, false],
      [2, 30, false],
    ]);
  });

  it("derives per-person save status and landing", () => {
    const out = takeInputs(snap, [
      row({ participant_id: "p_host", landed: true }),
      row({ file_ack: false }),
    ]);
    expect(out[0]?.people).toEqual([
      { id: "p_host", name: "Hana", status: "saved" },
      { id: "p_g", name: "Bo", status: "saving" },
    ]);
    expect(out[0]?.landed).toBe(false);
    expect(out[1]?.people[0]?.status).toBe("waiting");
    const failed = takeInputs(snap, [row({ land_failed: true })]);
    expect(failed[0]?.people[1]?.status).toBe("failed");
  });

  it("uses the live clock for the open take and lists clip times", () => {
    const live = { ...snap, state: "recording" as const, recording_ms: 4000 };
    const out = takeInputs(live, [], {
      takeIndex: 1,
      known: true,
      regions: [
        { segmentIndex: 0, startMs: 2500, endMs: 3000, segmentStartMs: 2500 },
      ],
    });
    expect(out[1]).toMatchObject({ open: true, lengthSec: 4 });
    expect(out[1]?.people[0]?.clipping?.regions[0]?.startMs).toBe(2500);
    expect(out[0]?.people.some((person) => person.clipping)).toBe(false);
  });

  it("reads each guest's clipping from the uploaded segment rows", () => {
    const out = takeInputs(snap, [
      row({
        clipping_regions: [
          [1000, 2000],
          [9000, 9500],
        ],
        join_offset_ms: 500,
        clipping_truncated: true,
      }),
      row({ participant_id: "p_host" }),
    ]);
    const bo = out[0]?.people.find((person) => person.id === "p_g");
    expect(bo?.clipping).toMatchObject({
      takeIndex: 0,
      truncated: true,
      regions: [
        { segmentIndex: 0, startMs: 1500, endMs: 2500, segmentStartMs: 1000 },
        { segmentIndex: 0, startMs: 9500, endMs: 10_000, segmentStartMs: 9000 },
      ],
    });
    expect(
      out[0]?.people.find((person) => person.id === "p_host"),
    ).not.toHaveProperty("clipping");
    expect(out[1]?.people[0]).not.toHaveProperty("clipping");
  });

  it("prefers the host's own keeper clipping over its uploaded rows", () => {
    const out = takeInputs(
      snap,
      [row({ participant_id: "p_host", clipping_regions: [[100, 200]] })],
      {
        takeIndex: 0,
        known: true,
        regions: [
          { segmentIndex: 0, startMs: 700, endMs: 800, segmentStartMs: 700 },
        ],
      },
    );
    expect(out[0]?.people[0]?.clipping?.regions[0]?.startMs).toBe(700);
  });
});

describe("noteItems", () => {
  it("is empty without comments", () => {
    expect(noteItems(null)).toEqual([]);
    expect(noteItems(recordSnapshot())).toEqual([]);
  });

  it("resolves authors by participant id, even with duplicate names", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [
          host,
          recordParticipant({ participant_id: "a", display_name: "Bo" }),
          recordParticipant({ participant_id: "b", display_name: "Bo" }),
        ],
        comments: [
          {
            id: "1",
            take_index: 0,
            recording_ms: 0,
            pressed_wall_ms: 0,
            author: "b",
            body: "x",
          },
          {
            id: "2",
            take_index: 0,
            recording_ms: 0,
            pressed_wall_ms: 0,
            author: "gone",
            body: "y",
          },
        ],
      }),
    );
    expect(items[0]?.author).toEqual({ id: "b", name: "Bo", colorIndex: 2 });
    expect(items[1]?.author).toEqual({ id: "gone", name: "gone" });
  });

  it("maps markers and notes onto the recording clock", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        comments: [
          {
            id: "1",
            take_index: 0,
            recording_ms: 724_000,
            pressed_wall_ms: 0,
            author: "p_g",
            body: "Marker",
          },
          {
            id: "2",
            take_index: 0,
            recording_ms: 5000,
            pressed_wall_ms: 0,
            author: "p_host",
            body: "Retake this",
          },
        ],
      }),
    );
    expect(items).toEqual([
      {
        id: "1",
        kind: "marker",
        author: { id: "p_g", name: "Bo", colorIndex: 1 },
        time: "12:04",
      },
      {
        id: "2",
        kind: "note",
        author: { id: "p_host", name: "Hana", colorIndex: 0 },
        time: "0:05",
        text: "Retake this",
      },
    ]);
  });
});
