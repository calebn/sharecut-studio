import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject, recordParticipant } from "../test/fixtures";
import { ApiError } from "../utils/apiError";
import { useRecordHostStore } from "./hostStore";
import {
  cancelPreRollTimer,
  recordOrSkipPreRoll,
  shouldPreRoll,
} from "./preRoll";
import { PRE_ROLL_ANNOUNCEMENT, PRE_ROLL_SKIP_GUARD_MS } from "./preRollClock";
import type { RecordSnapshot } from "./types";

const postHost = vi.fn();
const loadState = vi.fn();
const prepareStorage = vi.hoisted(() => vi.fn());

vi.mock("../desktop/useDesktopCloseGuard", () => ({
  publishDesktopCloseGuard: vi.fn(),
}));
vi.mock("./hostKeeperStorage", () => ({
  prepareHostKeeperStorage: () => prepareStorage(),
}));
vi.mock("../api", () => ({
  postHostRecordCommand: (...args: unknown[]) => postHost(...args),
  loadHostRecordState: (...args: unknown[]) => loadState(...args),
}));

const lobby = (extra: Partial<RecordSnapshot> = {}): RecordSnapshot => ({
  session_id: "room1",
  state: "lobby",
  take_index: -1,
  recording_ms: 0,
  start_blockers: [],
  participants: [],
  caps: { recorded: 4, producers: 2 },
  ...extra,
});

const counting = (): RecordSnapshot =>
  lobby({
    pre_roll: { round: 1, requested_wall_ms: 0, duration_ms: 3000 },
    pre_roll_left_ms: 3000,
  });

const recording = (extra: Partial<RecordSnapshot> = {}): RecordSnapshot =>
  lobby({ state: "recording", take_index: 0, takes: [], ...extra });

const commands = () => postHost.mock.calls.map((call) => call[1]);
const startCalls = () =>
  postHost.mock.calls.filter((call) => call[1] === "Start");

describe("recordOrSkipPreRoll", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
    postHost.mockReset();
    loadState.mockReset();
    prepareStorage.mockReset();
    prepareStorage.mockResolvedValue(undefined);
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    cancelPreRollTimer();
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.setState({ startPending: false, transportError: null });
    useRecordHostStore.getState().setSnapshot(lobby());
  });

  afterEach(() => {
    cancelPreRollTimer();
    vi.useRealTimers();
  });

  it("announces the countdown without waiting it out, then Starts once at due", async () => {
    postHost.mockResolvedValueOnce(counting());
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    await recordOrSkipPreRoll();
    expect(commands()).toEqual(["PreRoll"]);
    expect(announce).toHaveBeenCalledWith(PRE_ROLL_ANNOUNCEMENT, {
      toast: false,
    });
    expect(useRecordHostStore.getState().preRoll?.round).toBe(1);

    postHost.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(2999);
    expect(startCalls()).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(2);
    expect(startCalls()).toEqual([
      ["/tmp/p.json", "Start", { expected_take_index: -1 }],
    ]);
    await vi.advanceTimersByTimeAsync(5000);
    expect(startCalls()).toHaveLength(1);
    expect(useRecordHostStore.getState().preRoll).toBeNull();
    // The spoken line leaves the status region once the take starts (#6510 REC-04).
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("keeps a newer line someone announced during the count", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    useDawStore.getState().announceStatus("Ben joined", { toast: false });
    postHost.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(3001);
    expect(useDawStore.getState().statusAnnouncement).toBe("Ben joined");
  });

  it("prepares keeper storage when the host's mic is on", async () => {
    useRecordHostStore.getState().setSnapshot(
      lobby({
        participants: [
          {
            participant_id: "p_host",
            role: "host",
            display_name: "Host",
            connected: true,
            consented: true,
            muted: false,
            headphones_ack: false,
            joined_wall_ms: 0,
            removed: false,
          },
        ],
      }),
    );
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    expect(prepareStorage).toHaveBeenCalledTimes(1);
  });

  it("ignores a second tap inside the guard, then a later tap starts now", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    await vi.advanceTimersByTimeAsync(PRE_ROLL_SKIP_GUARD_MS - 100);
    await recordOrSkipPreRoll();
    expect(startCalls()).toHaveLength(0);

    postHost.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(200);
    await recordOrSkipPreRoll();
    expect(startCalls()).toEqual([
      ["/tmp/p.json", "Start", { expected_take_index: -1, without: [] }],
    ]);
    // the cleared timer never sends a second Start
    await vi.advanceTimersByTimeAsync(10_000);
    expect(startCalls()).toHaveLength(1);
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("skips a countdown another tab opened, without holding a timer", async () => {
    useRecordHostStore.getState().setSnapshot(counting());
    postHost.mockResolvedValueOnce(recording());
    await recordOrSkipPreRoll();
    expect(commands()).toEqual(["Start"]);
  });

  it("swallows a superseded Start silently", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    postHost.mockRejectedValueOnce(
      new ApiError("start superseded: the take already changed", null, 400),
    );
    loadState.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(3001);
    expect(useRecordHostStore.getState().transportError).toBeNull();
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("surfaces a blocker refusal at 0 and clears the countdown", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    postHost.mockRejectedValueOnce(
      new ApiError("cannot start: Ava has not accepted recording", null, 400),
    );
    loadState.mockResolvedValueOnce(lobby());
    await vi.advanceTimersByTimeAsync(3001);
    expect(useRecordHostStore.getState().transportError).toBe(
      "cannot start: Ava has not accepted recording",
    );
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("sends one plain Start to an older server that refuses PreRoll", async () => {
    postHost.mockRejectedValueOnce(
      new ApiError(
        "unknown record command type",
        "invalid_record_request",
        400,
      ),
    );
    postHost.mockResolvedValueOnce(recording());
    await recordOrSkipPreRoll();
    expect(postHost.mock.calls.map((call) => [call[1], call[2]])).toEqual([
      ["PreRoll", { without: [] }],
      ["Start", { expected_take_index: -1, without: [] }],
    ]);
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("surfaces any other refusal of PreRoll and starts nothing", async () => {
    postHost.mockRejectedValueOnce(
      new ApiError("cannot start: Ava has not accepted recording", null, 400),
    );
    await expect(recordOrSkipPreRoll()).rejects.toThrow(/Ava/);
    expect(startCalls()).toHaveLength(0);
  });

  it("starts at once with the setting off, on a later take, or with a room-tone round live", async () => {
    postHost.mockResolvedValue(recording());
    const cases: Partial<RecordSnapshot>[] = [
      { pre_roll_enabled: false },
      { state: "stopped", take_index: 0, takes: [] },
      {
        room_tone: {
          round: 1,
          requested_wall_ms: 0,
          duration_ms: 60000,
          participant_ids: [],
        },
        countdown_left_ms: 20000,
      },
    ];
    for (const extra of cases) {
      postHost.mockClear();
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(lobby(extra));
      await recordOrSkipPreRoll();
      expect(commands()).toEqual(["Start"]);
    }
  });

  it("still fires after the Record stage unmounts, and not after the room is replaced", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    // no component holds the timer: only the store does
    postHost.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(3001);
    expect(startCalls()).toHaveLength(1);

    postHost.mockClear();
    useRecordHostStore.getState().setSnapshot(lobby({ session_id: "room2" }));
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    useRecordHostStore.getState().setSnapshot(lobby({ session_id: "room3" }));
    expect(useRecordHostStore.getState().preRoll).toBeNull();
    await vi.advanceTimersByTimeAsync(5000);
    expect(startCalls()).toHaveLength(0);
  });

  it("keeps the timer when the skip's Start is refused, so the countdown still ends in a Start", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    await vi.advanceTimersByTimeAsync(PRE_ROLL_SKIP_GUARD_MS + 100);
    postHost.mockRejectedValueOnce(
      new ApiError("cannot start: Ava has not accepted recording", null, 400),
    );
    loadState.mockResolvedValueOnce(counting());
    await expect(recordOrSkipPreRoll()).rejects.toThrow(/Ava/);
    expect(useRecordHostStore.getState().preRoll?.round).toBe(1);
    postHost.mockResolvedValueOnce(recording());
    await vi.advanceTimersByTimeAsync(3000);
    expect(startCalls().length).toBe(2);
    expect(startCalls().at(-1)).toEqual([
      "/tmp/p.json",
      "Start",
      { expected_take_index: -1 },
    ]);
  });

  it("swallows a superseded skip the way the timer path does", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    await vi.advanceTimersByTimeAsync(PRE_ROLL_SKIP_GUARD_MS + 100);
    postHost.mockRejectedValueOnce(
      new ApiError("start superseded: the take already changed", null, 400),
    );
    loadState.mockResolvedValueOnce(recording());
    await expect(recordOrSkipPreRoll()).resolves.toBeUndefined();
    expect(useRecordHostStore.getState().transportError).toBeNull();
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
    // the verified refusal also ends the close-guard risk
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("tells the host when a superseded skip left the room somewhere else", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    await vi.advanceTimersByTimeAsync(PRE_ROLL_SKIP_GUARD_MS + 100);
    postHost.mockRejectedValueOnce(
      new ApiError("start superseded: the take already changed", null, 400),
    );
    loadState.mockResolvedValueOnce(lobby());
    await expect(recordOrSkipPreRoll()).rejects.toThrow(
      "The take changed on another screen. Press Record again.",
    );
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("a tap in the hold after the 1 is a Start, never a second countdown", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    // the timer Start was refused and the hold is showing: 3.5 s after the round opened
    postHost.mockRejectedValueOnce(
      new ApiError("cannot start: Ava has not accepted recording", null, 400),
    );
    loadState.mockResolvedValueOnce(counting());
    await vi.advanceTimersByTimeAsync(3500);
    postHost.mockClear();
    postHost.mockResolvedValueOnce(recording());
    useRecordHostStore.getState().setSnapshot({
      ...counting(),
      server_time_ns: 3500 * 1e6,
    });
    await recordOrSkipPreRoll();
    expect(commands()).toEqual(["Start"]);
  });

  it("a timer armed for an earlier round does not Start a later one", async () => {
    postHost.mockResolvedValueOnce(counting());
    await recordOrSkipPreRoll();
    useRecordHostStore.getState().setSnapshot({
      ...counting(),
      pre_roll: { round: 2, requested_wall_ms: 100, duration_ms: 3000 },
      server_time_ns: 200 * 1e6,
    });
    await vi.advanceTimersByTimeAsync(5000);
    expect(startCalls()).toHaveLength(0);
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("falls back to one plain Start when a stale tab finds the setting off", async () => {
    postHost.mockRejectedValueOnce(
      new ApiError("Quiet please is off for this room", null, 400),
    );
    postHost.mockResolvedValueOnce(recording());
    await recordOrSkipPreRoll();
    expect(postHost.mock.calls.map((call) => [call[1], call[2]])).toEqual([
      ["PreRoll", { without: [] }],
      ["Start", { expected_take_index: -1, without: [] }],
    ]);
    expect(useRecordHostStore.getState().transportError).toBeNull();
  });

  it("swallows a first-take PreRoll refusal when the store is already recording", async () => {
    postHost.mockImplementationOnce(async () => {
      useRecordHostStore.getState().setSnapshot(recording());
      throw new ApiError(
        "Quiet please only runs before the first take",
        null,
        400,
      );
    });
    await expect(recordOrSkipPreRoll()).resolves.toBeUndefined();
    expect(commands()).toEqual(["PreRoll"]);
    expect(startCalls()).toHaveLength(0);
    expect(loadState).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().transportError).toBeNull();
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("hydrates recording state and swallows a first-take PreRoll refusal when another surface started first", async () => {
    postHost.mockRejectedValueOnce(
      new ApiError("Quiet please only runs before the first take", null, 400),
    );
    loadState.mockResolvedValueOnce(recording());
    await expect(recordOrSkipPreRoll()).resolves.toBeUndefined();
    expect(commands()).toEqual(["PreRoll"]);
    expect(startCalls()).toHaveLength(0);
    expect(loadState).toHaveBeenCalledWith("/tmp/p.json");
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
    expect(useRecordHostStore.getState().transportError).toBeNull();
    expect(useRecordHostStore.getState().preRoll).toBeNull();
  });

  it("rethrows a first-take PreRoll refusal when the room is not recording", async () => {
    const cases: Array<() => void> = [
      () =>
        loadState.mockResolvedValueOnce(
          lobby({ state: "stopped", take_index: 0 }),
        ),
      () => loadState.mockResolvedValueOnce(lobby()),
      () =>
        loadState.mockResolvedValueOnce(
          recording({ session_id: "other-room" }),
        ),
      () => loadState.mockRejectedValueOnce(new Error("network down")),
    ];
    for (const stubLoad of cases) {
      postHost.mockClear();
      loadState.mockClear();
      useRecordHostStore.getState().setSnapshot(lobby());
      postHost.mockRejectedValueOnce(
        new ApiError("Quiet please only runs before the first take", null, 400),
      );
      stubLoad();
      await expect(recordOrSkipPreRoll()).rejects.toThrow(
        /Quiet please only runs before the first take/,
      );
      expect(startCalls()).toHaveLength(0);
    }
  });

  describe("with a guest who has not joined", () => {
    const ben = (extra: Partial<RecordSnapshot> = {}) =>
      lobby({
        start_blockers: [
          {
            code: "consent_pending",
            participant_id: "p_ben",
            display_name: "Ben",
          },
        ],
        participants: [
          {
            participant_id: "p_host",
            role: "host",
            display_name: "Host",
            connected: true,
            consented: true,
            muted: false,
            headphones_ack: false,
            joined_wall_ms: 0,
            removed: false,
          },
        ],
        ...extra,
      });

    beforeEach(() => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(ben());
    });

    it("opens the prompt and sends nothing", async () => {
      await recordOrSkipPreRoll();
      expect(postHost).not.toHaveBeenCalled();
      expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
    });

    it("does nothing on a second press while the prompt is open", async () => {
      await recordOrSkipPreRoll();
      await recordOrSkipPreRoll();
      expect(postHost).not.toHaveBeenCalled();
    });

    it("sends the skip with the take it expects, and the countdown with it", async () => {
      postHost.mockResolvedValueOnce(counting());
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      expect(postHost.mock.calls.map((call) => [call[1], call[2]])).toEqual([
        ["PreRoll", { without: ["p_ben"] }],
      ]);
      expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
    });

    it("sends a skip with a Start once the first take is behind it", async () => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore
        .getState()
        .setSnapshot(ben({ state: "stopped", take_index: 0, takes: [] }));
      postHost.mockResolvedValueOnce(recording());
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      expect(postHost.mock.calls.map((call) => [call[1], call[2]])).toEqual([
        ["Start", { expected_take_index: 0, without: ["p_ben"] }],
      ]);
    });

    it("does not cover a second guest with the first one's skip", async () => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(
        ben({
          start_blockers: [
            {
              code: "consent_pending",
              participant_id: "p_ben",
              display_name: "Ben",
            },
            {
              code: "consent_pending",
              participant_id: "p_cy",
              display_name: "Cy",
            },
          ],
        }),
      );
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      expect(postHost).not.toHaveBeenCalled();
      expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
    });

    it("fails with the mic-off reason instead of opening the prompt when nobody has accepted", async () => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(ben({ participants: [] }));
      await expect(recordOrSkipPreRoll()).rejects.toThrow(
        "Your mic is off. Start is available when a guest has accepted.",
      );
      expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
    });

    it("does not start a take from a command while the only mic is missing", async () => {
      const alone = ben({
        participants: [
          recordParticipant({ participant_id: "p_host", role: "host" }),
        ],
        start_blockers: [],
      });
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(alone);
      useRecordHostStore.getState().setMicMissing(true);
      await expect(recordOrSkipPreRoll()).rejects.toThrow(
        "Your mic isn't ready. Start is available when it is, or when a guest has accepted.",
      );
      expect(postHost).not.toHaveBeenCalled();
      useRecordHostStore.getState().setMicMissing(false);
    });

    it("reopens the prompt with the current names when the server refuses a Start", async () => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore
        .getState()
        .setSnapshot(ben({ pre_roll_enabled: false }));
      postHost.mockRejectedValueOnce(
        new ApiError(
          "cannot start: Ava has not accepted recording",
          "record_start_waiting",
          400,
        ),
      );
      loadState.mockResolvedValueOnce(
        ben({
          pre_roll_enabled: false,
          server_time_ns: 5,
          start_blockers: [
            {
              code: "consent_pending",
              participant_id: "p_ava",
              display_name: "Ava",
            },
          ],
        }),
      );
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
      expect(useRecordHostStore.getState().startPending).toBe(false);
    });

    it("ends the count when Start now is refused for a guest who must join again", async () => {
      postHost.mockResolvedValueOnce(counting());
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      await vi.advanceTimersByTimeAsync(PRE_ROLL_SKIP_GUARD_MS + 100);
      postHost.mockRejectedValueOnce(
        new ApiError(
          "cannot start: Ava has not accepted recording",
          "record_start_waiting",
          400,
        ),
      );
      loadState.mockResolvedValueOnce({
        ...counting(),
        server_time_ns: 9,
        pre_roll: {
          round: 1,
          requested_wall_ms: 0,
          duration_ms: 3000,
          participant_ids: ["p_host", "p_ava"],
        },
        start_blockers: [
          {
            code: "consent_pending",
            participant_id: "p_ava",
            display_name: "Ava",
          },
        ],
      });
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      expect(useRecordHostStore.getState().transportError).toBe(
        "Ava needs to join again, so the take didn't start.",
      );
      expect(useRecordHostStore.getState().preRoll).toBeNull();
      const before = startCalls().length;
      await vi.advanceTimersByTimeAsync(5000);
      expect(startCalls()).toHaveLength(before);
    });

    it("sends one Start at zero when a guest becomes pending during the count", async () => {
      postHost.mockResolvedValueOnce(counting());
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      useRecordHostStore.getState().setSnapshot(
        lobby({
          server_time_ns: 7,
          pre_roll: { round: 1, requested_wall_ms: 0, duration_ms: 3000 },
          pre_roll_left_ms: 2000,
          start_blockers: [
            {
              code: "consent_pending",
              participant_id: "p_cy",
              display_name: "Cy",
            },
          ],
        }),
      );
      postHost.mockResolvedValueOnce(recording());
      await vi.advanceTimersByTimeAsync(3100);
      expect(startCalls()).toHaveLength(1);
      expect(startCalls()[0]).toEqual([
        "/tmp/p.json",
        "Start",
        { expected_take_index: -1 },
      ]);
    });

    it("words a refusal at zero for the guest who needs to join again", async () => {
      useRecordHostStore.getState().setSnapshot(null);
      useRecordHostStore.getState().setSnapshot(ben());
      postHost.mockResolvedValueOnce(counting());
      await recordOrSkipPreRoll({ without: ["p_ben"] });
      postHost.mockRejectedValueOnce(
        new ApiError(
          "cannot start: Ava has not accepted recording",
          "record_start_waiting",
          400,
        ),
      );
      loadState.mockResolvedValueOnce(
        lobby({
          server_time_ns: 9,
          pre_roll: {
            round: 1,
            requested_wall_ms: 0,
            duration_ms: 3000,
            participant_ids: ["p_host", "p_ava"],
          },
          start_blockers: [
            {
              code: "consent_pending",
              participant_id: "p_ava",
              display_name: "Ava",
            },
          ],
        }),
      );
      await vi.advanceTimersByTimeAsync(3001);
      expect(useRecordHostStore.getState().transportError).toBe(
        "Ava needs to join again, so the take didn't start.",
      );
      expect(useRecordHostStore.getState().startPending).toBe(false);
    });
  });

  it("shouldPreRoll needs a first take, the setting, no blockers", () => {
    expect(shouldPreRoll(lobby(), 0)).toBe(true);
    expect(shouldPreRoll(lobby({ pre_roll_enabled: false }), 0)).toBe(false);
    expect(
      shouldPreRoll(lobby({ start_blockers: [{ code: "no_recorder" }] }), 0),
    ).toBe(false);
    expect(shouldPreRoll(counting(), 0)).toBe(false);
    const pending = lobby({
      start_blockers: [
        {
          code: "consent_pending",
          participant_id: "p_ben",
          display_name: "Ben",
        },
      ],
    });
    expect(shouldPreRoll(pending, 0)).toBe(false);
    expect(shouldPreRoll(pending, 0, ["p_ben"])).toBe(true);
  });
});
