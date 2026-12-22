import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRecordHostStore } from "../record/hostStore";
import { useDawStore } from "../state/dawStore";
import {
  minimalProject,
  recordParticipant,
  recordSnapshot,
} from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { executePointerCommand } from "./pointer";
import { runAndAnnounceRefusal } from "./refusal";
import { registerDawCommands } from "./register";

const submit = vi.hoisted(() => vi.fn());
const land = vi.hoisted(() => vi.fn());

vi.mock("../record/hostTransport", () => ({
  submitHostRecordTransport: (...args: unknown[]) => submit(...args),
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, hostLandRecord: (...args: unknown[]) => land(...args) };
});

const TRANSPORT_COMMANDS = [
  ["record.start", "Start"],
  ["record.pause", "Pause"],
  ["record.resume", "Resume"],
  ["record.stop", "Stop"],
  ["record.roomTone", "RoomToneCountdown"],
] as const;

describe("record transport command failures", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    submit.mockReset();
    land.mockReset();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({ stage: "edit" });
    useDawStore.setState({
      statusAnnouncement: "",
    });
    useRecordHostStore.getState().setTransportError(null);
    useRecordHostStore.setState({
      connected: true,
      recordSettled: true,
      snapshot: recordSnapshot({
        state: "lobby",
        take_index: 0,
        pre_roll_enabled: false,
      }),
    });
  });

  afterEach(() => {
    useRecordHostStore.getState().setTransportError(null);
    useRecordHostStore.setState({
      connected: false,
      snapshot: null,
      recordAttachFailed: false,
      recordSettled: false,
    });
  });

  it.each(TRANSPORT_COMMANDS)(
    "%s failure sets the error and announces",
    async (id, type) => {
      submit.mockRejectedValue(new Error("Room is not ready"));
      const result = await execute(id);
      expect(result.status).toBe("disabled");
      expect(submit).toHaveBeenCalledWith(
        type,
        ...(type === "Start" ? [{ expected_take_index: 0, without: [] }] : []),
      );
      expect(useRecordHostStore.getState().transportError).toBe(
        "Room is not ready",
      );
      expect(useDawStore.getState().stage).toBe("edit");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Room is not ready",
      );
    },
  );

  it("record.setTarget requires an explicit target and reports a refusal", async () => {
    expect(await execute("record.setTarget")).toEqual({
      status: "disabled",
      reason: "Choose where this session lands on the Record stage.",
    });
    expect(submit).not.toHaveBeenCalled();
    submit.mockResolvedValue(undefined);
    expect(
      await execute("record.setTarget", { target: { kind: "start" } }),
    ).toEqual({ status: "ok" });
    expect(submit).toHaveBeenCalledWith("SetTarget", {
      target: { kind: "start" },
    });
    submit.mockRejectedValue(new Error("the target is locked"));
    const result = await execute("record.setTarget", {
      target: { kind: "end" },
    });
    expect(result.status).toBe("disabled");
    expect(useRecordHostStore.getState().transportError).toBe(
      "the target is locked",
    );
  });

  it("record.roomTone announces the round once the room accepts it", async () => {
    submit.mockResolvedValue(undefined);
    expect(await execute("record.roomTone")).toEqual({ status: "ok" });
    expect(submit).toHaveBeenCalledWith("RoomToneCountdown");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Room tone started. Quiet please.",
    );
  });

  it("record.setGuestsSeeNotes toggles snapshot.guests_see_notes and honors explicit enabled", async () => {
    submit.mockResolvedValue(undefined);
    useRecordHostStore.setState({
      snapshot: recordSnapshot({ state: "lobby", guests_see_notes: false }),
    });
    expect(await execute("record.setGuestsSeeNotes")).toEqual({ status: "ok" });
    expect(submit).toHaveBeenLastCalledWith("SetGuestsSeeNotes", {
      enabled: true,
    });
    useRecordHostStore.setState({
      snapshot: recordSnapshot({ state: "lobby", guests_see_notes: true }),
    });
    expect(await execute("record.setGuestsSeeNotes")).toEqual({ status: "ok" });
    expect(submit).toHaveBeenLastCalledWith("SetGuestsSeeNotes", {
      enabled: false,
    });
    expect(
      await execute("record.setGuestsSeeNotes", { enabled: true }),
    ).toEqual({ status: "ok" });
    expect(submit).toHaveBeenLastCalledWith("SetGuestsSeeNotes", {
      enabled: true,
    });
  });

  it("clears a previous error on success", async () => {
    useRecordHostStore.getState().setTransportError("old");
    submit.mockResolvedValue(undefined);
    expect(await execute("record.start")).toEqual({ status: "ok" });
    expect(useRecordHostStore.getState().transportError).toBeNull();
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("announces a failure and keeps it for the stage off the Record stage", async () => {
    submit.mockRejectedValue(new Error("nope"));
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    expect(await runAndAnnounceRefusal(() => execute("record.stop"))).toEqual({
      status: "disabled",
      reason: "nope",
      told: true,
    });
    expect(announced).toHaveBeenCalledTimes(1);
    expect(announced).toHaveBeenCalledWith("nope", { tone: "error" });
    expect(useDawStore.getState().statusAnnouncement).toBe("nope");
    expect(useRecordHostStore.getState().transportError).toBe("nope");
  });

  it("shows a failure on the Record stage without a second announcement", async () => {
    useDawStore.setState({ stage: "record" });
    submit.mockRejectedValue(new Error("nope"));
    const result = await execute("record.pause");
    expect(result).toEqual({ status: "disabled", reason: "nope" });
    expect(useRecordHostStore.getState().transportError).toBe("nope");
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("lets the palette wrapper announce the Record-stage fallback", async () => {
    useDawStore.setState({ stage: "record" });
    submit.mockRejectedValue(new Error("nope"));
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    const result = await runAndAnnounceRefusal(() => execute("record.pause"));
    expect(result).toEqual({ status: "disabled", reason: "nope" });
    expect(announced).toHaveBeenCalledTimes(1);
    expect(announced).toHaveBeenCalledWith("nope", { tone: "error" });
    expect(useRecordHostStore.getState().transportError).toBe("nope");
  });

  it("keeps a land failure visible", async () => {
    land.mockRejectedValue(new Error("Land failed"));
    const result = await execute("record.land");
    expect(result.status).toBe("disabled");
    expect(useRecordHostStore.getState().transportError).toBe("Land failed");
  });

  describe("with no record room", () => {
    const ROOM_COMMANDS = [
      ...TRANSPORT_COMMANDS.map(([id]) => id),
      "record.setPreRoll",
      "record.setGuestsSeeNotes",
      "record.setTarget",
      "record.land",
    ];

    it.each(ROOM_COMMANDS)(
      "%s refuses without a request, an error or an announcement",
      async (id) => {
        useRecordHostStore.setState({ snapshot: null });
        const refusal = {
          status: "disabled",
          reason: "Create a record room first.",
        };
        expect(await execute(id, {}, { skipWhen: true })).toEqual(refusal);
        expect(await execute(id)).toEqual(refusal);
        expect(await executePointerCommand(id)).toEqual(refusal);
        expect(submit).not.toHaveBeenCalled();
        expect(land).not.toHaveBeenCalled();
        expect(useRecordHostStore.getState().transportError).toBeNull();
        expect(useDawStore.getState().statusAnnouncement).toBe("");
      },
    );

    it.each(["record.pause", "record.setPreRoll", "record.setGuestsSeeNotes"])(
      "%s still runs when the connection is unknown",
      async (id) => {
        useRecordHostStore.setState({ snapshot: null, connected: false });
        submit.mockResolvedValue(undefined);
        expect(await execute(id)).toEqual({ status: "ok" });
        expect(submit).toHaveBeenCalledTimes(1);
      },
    );

    it("record.land keeps the host-only refusal first", async () => {
      useRecordHostStore.setState({ snapshot: null });
      useDawStore.setState({ projectPath: "share:tok", guestMode: "edit" });
      expect(await execute("record.land", {}, { skipWhen: true })).toEqual({
        status: "disabled",
        reason: "Landing recordings is host-only",
      });
    });
  });
});

describe("record.start with a guest who has not joined", () => {
  const ben = {
    code: "consent_pending" as const,
    participant_id: "p_ben",
    display_name: "Ben",
  };

  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    submit.mockReset();
    submit.mockResolvedValue(undefined);
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({ stage: "record" });
    useRecordHostStore.getState().setStartPromptOpen(false);
    useRecordHostStore.setState({
      connected: true,
      recordSettled: true,
      snapshot: recordSnapshot({
        state: "lobby",
        take_index: 0,
        pre_roll_enabled: false,
        start_blockers: [ben],
        participants: [
          recordParticipant({ participant_id: "p_host", role: "host" }),
        ],
      }),
    });
  });

  afterEach(() => {
    useRecordHostStore.getState().setStartPromptOpen(false);
    useRecordHostStore.setState({ connected: false, snapshot: null });
  });

  it("opens the prompt and sends no Start", async () => {
    expect(await execute("record.start")).toEqual({ status: "ok" });
    expect(submit).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
  });

  it("opens the Record stage first when it runs from another stage", async () => {
    useDawStore.setState({ stage: "edit" });
    expect(await execute("record.start")).toEqual({ status: "ok" });
    expect(useDawStore.getState().stage).toBe("record");
    expect(submit).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
  });

  it("starts with exactly the ids it is given, and no prompt", async () => {
    expect(await execute("record.start", { without: ["p_ben"] })).toEqual({
      status: "ok",
    });
    expect(submit).toHaveBeenCalledWith("Start", {
      expected_take_index: 0,
      without: ["p_ben"],
    });
    expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
  });

  it("ignores ids that are not strings", async () => {
    await execute("record.start", { without: ["p_ben", 7, null] });
    expect(submit).toHaveBeenCalledWith("Start", {
      expected_take_index: 0,
      without: ["p_ben"],
    });
  });

  it("does nothing on R while the prompt is open, and opens it on the first R", async () => {
    useRecordHostStore.setState({ startPromptOpen: false });
    const { setRoomKeys } = await import("../state/roomKeys");
    setRoomKeys({
      take: "idle",
      start: () => void execute("record.start"),
      stop: undefined,
      pause: undefined,
      mute: undefined,
    });
    expect(await execute("room.take")).toEqual({ status: "ok" });
    await vi.waitFor(() =>
      expect(useRecordHostStore.getState().startPromptOpen).toBe(true),
    );
    expect(await execute("room.take")).toEqual({ status: "ok" });
    await Promise.resolve();
    expect(submit).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
    setRoomKeys(null);
  });

  it("starts on R during a count even when a stale prompt flag is set", async () => {
    const { setRoomKeys } = await import("../state/roomKeys");
    useRecordHostStore.setState({
      snapshot: recordSnapshot({
        state: "lobby",
        take_index: -1,
        start_blockers: [],
        pre_roll: { round: 1, requested_wall_ms: 0, duration_ms: 3000 },
        pre_roll_left_ms: 3000,
        participants: [
          recordParticipant({ participant_id: "p_host", role: "host" }),
        ],
      }),
      startPromptOpen: true,
    });
    setRoomKeys({
      take: "idle",
      start: () => void execute("record.start"),
      stop: undefined,
      pause: undefined,
      mute: undefined,
    });
    expect(await execute("room.take")).toEqual({ status: "ok" });
    await vi.waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
    expect(submit.mock.calls[0]?.[0]).toBe("Start");
    setRoomKeys(null);
  });
});
