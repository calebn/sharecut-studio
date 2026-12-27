import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAskStore } from "../feedback/ask";
import type { EndResult } from "../stage/hosts/shareFlowContext";
import { deferred } from "../test/deferred";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import type { EndUnsaved, EndUnsavedRead } from "./endRoom";
import { useRecordHostStore } from "./hostStore";
import type { RecordSnapshot } from "./types";
import { END_ROOM_COPY, type EndRoomLive, useEndRoom } from "./useEndRoom";
import type { HostCommandOutcome } from "./useHostRoom";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const ava = recordParticipant({ participant_id: "g1", display_name: "Ava" });
const bo = recordParticipant({ participant_id: "g2", display_name: "Bo" });

const take = (ids: string[]) => ({
  take_index: 0,
  session_start_wall_ms: 0,
  session_start_iso: "",
  pauses: [],
  consented_participant_ids: ids,
  segment_reports: ids.includes("p_host")
    ? { p_host: 1 }
    : ({} as Record<string, number>),
});

const row = (
  participant_id: string,
  fields: { landed?: boolean; land_failed?: boolean; file_ack?: boolean } = {
    landed: true,
    file_ack: true,
  },
) => ({
  take_index: 0,
  segment_index: 0,
  participant_id,
  acked_parts: [0],
  ...fields,
});

const snap = (over: Partial<RecordSnapshot> = {}) =>
  recordSnapshot({
    state: "recording",
    take_index: 0,
    participants: [host, ava],
    takes: [take(["p_host", "g1"])],
    ...over,
  });

const SAVED: EndUnsaved = { takes: 0, saving: 0, stalled: 0 };
const LANDED = [row("p_host"), row("g1")];
const liveOf = (over: Partial<EndRoomLive> = {}): EndRoomLive => ({
  segments: LANDED,
  segmentsSeq: 99,
  keeper: { settled: true, error: null },
  ...over,
});

const log: string[] = [];
const ask = vi.fn();
const stop = vi.fn();
const endRoom = vi.fn();
const refreshSegments = vi.fn();
const fetchUnsaved = vi.fn();
const read = async (id: string): Promise<EndUnsavedRead> => {
  const answer = await fetchUnsaved(id);
  return "kind" in answer ? answer : { kind: "counts", unsaved: answer };
};

function mount(
  live: EndRoomLive = liveOf(),
  withAsk = true,
  extra: {
    lostGraceMs?: number;
    readTimeoutMs?: number;
    blocked?: () => string | null;
  } = {},
) {
  return renderHook(
    (props: { live: EndRoomLive }) =>
      useEndRoom({
        live: props.live,
        stop,
        refreshSegments,
        fetchUnsaved: read,
        endRoom,
        ask: withAsk ? ask : undefined,
        lostGraceMs: 0,
        ...extra,
      }),
    { initialProps: { live } },
  );
}

const setSnapshot = (next: RecordSnapshot) =>
  act(() => useRecordHostStore.setState({ snapshot: next }));

const stopsTheTake = async (): Promise<HostCommandOutcome> => {
  log.push("stop");
  useRecordHostStore.getState().setSnapshot(snap({ state: "stopped" }));
  return { status: "ok" };
};

beforeEach(() => {
  log.length = 0;
  ask.mockReset();
  ask.mockImplementation(async () => {
    log.push("ask");
    return true;
  });
  stop.mockReset();
  stop.mockImplementation(stopsTheTake);
  endRoom.mockReset();
  endRoom.mockImplementation(async (): Promise<EndResult> => {
    log.push("revoke");
    return { status: "ended" };
  });
  let seq = 0;
  refreshSegments.mockReset();
  refreshSegments.mockImplementation(() => {
    seq += 1;
    log.push("poll");
    return seq;
  });
  fetchUnsaved.mockReset();
  fetchUnsaved.mockResolvedValue(SAVED);
  useAskStore.setState({ pending: null });
  useRecordHostStore.setState({
    snapshot: null,
    dropped: false,
    connected: true,
    endedSessionId: null,
    endingRoom: false,
  });
});

afterEach(() => {
  vi.useRealTimers();
});

const endNow = (result: { current: { end: () => Promise<void> } }) =>
  act(() => result.current.end());
const startEnd = (result: { current: { end: () => Promise<void> } }) =>
  act(async () => {
    void result.current.end();
  });

describe("useEndRoom", () => {
  describe("a change the revoke would refuse", () => {
    it("stops nothing and asks nothing while an Undo is open or a link change runs", async () => {
      setSnapshot(snap());
      const blocked = vi.fn(() => "Undo is still available.");
      const { result } = mount(liveOf(), true, { blocked });
      await endNow(result);
      expect(blocked).toHaveBeenCalled();
      expect(ask).not.toHaveBeenCalled();
      expect(stop).not.toHaveBeenCalled();
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe("Undo is still available.");
      expect(useRecordHostStore.getState().endingRoom).toBe(false);
    });

    it("goes ahead once nothing blocks it", async () => {
      setSnapshot(snap({ state: "lobby", take_index: -1 }));
      let reason: string | null =
        "Another change to the links is still running.";
      const { result } = mount(liveOf(), true, { blocked: () => reason });
      await endNow(result);
      expect(result.current.phase).toBe("failed");
      reason = null;
      ask.mockResolvedValueOnce(false);
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("idle");
    });
  });

  describe("guests' camera video", () => {
    const GRACE_MS = 5_000;
    const MB = 1_000_000;
    type Left = Record<string, number | null>;
    const tick = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    /** The room after its takes; `left` is what the guests' pages said of each. */
    const room = (...left: Left[]) =>
      roomOf(left.map((video_left) => ({ video_left })));
    const roomOf = (
      takes: { video_left?: Left; discarded?: boolean }[],
      participants = [host, ava, bo],
    ) =>
      snap({
        state: "stopped",
        take_index: takes.length - 1,
        participants,
        takes: takes.map((over, take_index) => ({
          ...take(["p_host", "g1", "g2"]),
          take_index,
          ...over,
        })),
      });
    const see = (next: RecordSnapshot) =>
      act(() => useRecordHostStore.getState().setSnapshot(next));
    const question = (names: string, rest: string) => ({
      title: `End room with some of ${names}'s video still missing?`,
      message: `${rest} still on their device and can't be sent once the room has ended. They can save a copy there and send it to you.`,
      keepLabel: "Keep room",
      actionLabel: "End room without the rest",
      danger: true,
    });
    const segments = [0, 1].flatMap((take_index) =>
      ["p_host", "g1", "g2"].map((id) => ({ ...row(id), take_index })),
    );
    const endIn = async (first: RecordSnapshot) => {
      see(first);
      const { result } = mount(liveOf({ segments }));
      await startEnd(result);
      return result;
    };

    beforeEach(() => {
      vi.useFakeTimers();
    });

    it.each<[string, RecordSnapshot, string, string]>([
      [
        "of a known size",
        room({ g1: 300 * MB }),
        "Ava",
        "Up to 300 MB of it is",
      ],
      ["of no known size", room({ g1: null }), "Ava", "The rest is"],
      [
        "of several takes",
        room({ g1: 300 * MB }, { g1: 100 * MB }),
        "Ava",
        "Up to 400 MB of it is",
      ],
      [
        "of an earlier take, when the last one had none",
        room({ g1: 300 * MB }, {}),
        "Ava",
        "Up to 300 MB of it is",
      ],
      [
        "of an earlier take, when the last one was discarded",
        roomOf([
          { video_left: { g1: 300 * MB } },
          { video_left: { g1: 5 }, discarded: true },
        ]),
        "Ava",
        "Up to 300 MB of it is",
      ],
      [
        "of several guests",
        room({ g1: 300 * MB, g2: 100 * MB }),
        "Ava and Bo",
        "Up to 400 MB of it is",
      ],
      [
        "of several guests, one unknown",
        room({ g1: null, g2: 300 * MB }),
        "Ava and Bo",
        "The rest is",
      ],
      [
        "of a guest who left",
        roomOf(
          [{ video_left: { g1: 300 * MB } }],
          [host, { ...ava, connected: false }],
        ),
        "Ava",
        "Up to 300 MB of it is",
      ],
    ])(
      "asks once, after a few seconds, about video %s",
      async (_, first, names, rest) => {
        const result = await endIn(first);
        const before = ask.mock.calls.length;
        await tick(GRACE_MS - 1);
        expect(ask).toHaveBeenCalledTimes(before);
        expect(endRoom).not.toHaveBeenCalled();
        ask.mockResolvedValueOnce(false);
        await tick(1);
        expect(ask).toHaveBeenCalledTimes(before + 1);
        expect(ask).toHaveBeenLastCalledWith(question(names, rest));
        expect(endRoom).not.toHaveBeenCalled();
        expect(result.current.phase).toBe("idle");
      },
    );

    it.each<[string, RecordSnapshot]>([
      ["nobody had a camera on", room({}, {})],
      ["a guest's page is older and says nothing", roomOf([{}])],
      [
        "everyone had sent everything before the stop",
        room({ g1: 0 }, { g1: 0, g2: 0 }),
      ],
      [
        "all that is left is of a discarded take",
        roomOf([{ video_left: { g1: null }, discarded: true }]),
      ],
      [
        "the guest was removed",
        roomOf(
          [{ video_left: { g1: 300 * MB } }],
          [host, { ...ava, removed: true, connected: false }, bo],
        ),
      ],
    ])("asks nothing and waits for nothing when %s", async (_, first) => {
      const result = await endIn(first);
      await tick(0);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("ended");
    });

    it("waits for the end of a take's video, then ends without asking", async () => {
      const result = await endIn(room({ g1: null }));
      see(room({ g1: 5 * MB }));
      await tick(GRACE_MS - 1);
      expect(endRoom).not.toHaveBeenCalled();
      see(room({ g1: 0 }));
      await tick(0);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("ended");
    });

    it("gives the end of the host's own video the same moment, and asks nothing", async () => {
      const saving = (saves: boolean) =>
        act(() =>
          useRecordHostStore.setState({
            hostVideo: {
              saving: saves,
              stopped: null,
              held: false,
              stuck: false,
            },
          }),
        );
      saving(true);
      const result = await endIn(room({ g1: 0 }));
      await tick(GRACE_MS - 1);
      expect(endRoom).not.toHaveBeenCalled();
      saving(false);
      await tick(0);
      expect(result.current.phase).toBe("ended");

      endRoom.mockClear();
      saving(true);
      const again = await endIn({
        ...room({ g1: 0 }),
        session_id: "rec-2",
      } as RecordSnapshot);
      await tick(GRACE_MS);
      expect(again.current.phase).toBe("ended");
      expect(ask).toHaveBeenCalledTimes(2);
      saving(false);
    });

    it("ends once the host agrees", async () => {
      const result = await endIn(room({ g1: null }));
      await tick(GRACE_MS);
      expect(ask).toHaveBeenCalledTimes(2);
      expect(result.current.phase).toBe("ended");
    });

    it("leaves the room open when it is cancelled in those seconds", async () => {
      const result = await endIn(room({ g1: null }));
      await tick(1_000);
      act(() => result.current.cancel());
      await tick(GRACE_MS);
      expect(result.current.phase).toBe("idle");
      expect(endRoom).not.toHaveBeenCalled();
    });
  });

  describe("asking", () => {
    it("ends an idle empty room on one tap, with no question", async () => {
      setSnapshot(
        recordSnapshot({
          state: "lobby",
          take_index: -1,
          participants: [host],
        }),
      );
      const { result } = mount(liveOf({ segments: [] }));
      await endNow(result);
      expect(ask).not.toHaveBeenCalled();
      expect(stop).not.toHaveBeenCalled();
      expect(endRoom).toHaveBeenCalledExactlyOnceWith("sess-1");
      expect(result.current.phase).toBe("ended");
    });

    it("asks when a guest is in the room, and Keep touches nothing", async () => {
      setSnapshot(snap({ state: "lobby", take_index: -1 }));
      ask.mockResolvedValueOnce(false);
      const { result } = mount();
      await endNow(result);
      expect(ask).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "End room for 1 guest?",
          keepLabel: "Keep room",
          actionLabel: "End room",
          danger: true,
        }),
      );
      expect(stop).not.toHaveBeenCalled();
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("idle");
    });

    it("reads who is in the room at the tap, not at the last render", async () => {
      setSnapshot(
        recordSnapshot({
          state: "lobby",
          take_index: -1,
          participants: [host],
        }),
      );
      const { result } = mount(liveOf({ segments: [] }));
      setSnapshot(
        recordSnapshot({
          state: "lobby",
          take_index: -1,
          participants: [host, ava],
        }),
      );
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(1);
    });

    it("closes the dialog when Cancel is pressed while it is open", async () => {
      setSnapshot(snap({ state: "lobby", take_index: -1 }));
      const { result } = mount(liveOf(), false);
      await startEnd(result);
      expect(useAskStore.getState().pending?.question.title).toBe(
        "End room for 1 guest?",
      );
      await act(async () => result.current.cancel());
      expect(useAskStore.getState().pending).toBeNull();
      expect(result.current.phase).toBe("idle");
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("ignores a second tap while the first is running", async () => {
      setSnapshot(snap());
      const gate = deferred<boolean>();
      ask.mockImplementationOnce(() => gate.promise);
      const { result } = mount();
      let first!: Promise<void>;
      await act(async () => {
        first = result.current.end();
        void result.current.end();
      });
      expect(ask).toHaveBeenCalledTimes(1);
      await act(async () => {
        gate.resolve(false);
        await first;
      });
      expect(result.current.phase).toBe("idle");
    });
  });

  describe("stopping", () => {
    it.each(["recording", "paused"] as const)(
      "stops a %s take before it waits, and revokes only after",
      async (state) => {
        setSnapshot(snap({ state }));
        const { result } = mount();
        await endNow(result);
        expect(log).toEqual(["ask", "stop", "poll", "revoke"]);
        expect(result.current.phase).toBe("ended");
      },
    );

    it("keeps the room and says why when the stop is refused, then ends on the next tap", async () => {
      setSnapshot(snap());
      stop.mockResolvedValueOnce({ status: "disabled", reason: "No room." });
      const { result } = mount();
      await endNow(result);
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe(
        "Couldn't stop the take. The room is still open. No room.",
      );
      expect(endRoom).not.toHaveBeenCalled();
      await endNow(result);
      expect(endRoom).toHaveBeenCalledTimes(1);
      expect(result.current.error).toBeNull();
    });

    it("shows the message of a stop that failed", async () => {
      setSnapshot(snap());
      stop.mockResolvedValueOnce({ status: "error", message: "Offline." });
      const { result } = mount();
      await endNow(result);
      expect(result.current.error).toContain("Offline.");
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("stops the take that started while the dialog was open", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const gate = deferred<boolean>();
      ask.mockImplementationOnce(() => gate.promise);
      const { result } = mount();
      let ended!: Promise<void>;
      await act(async () => {
        ended = result.current.end();
      });
      setSnapshot(snap({ state: "recording" }));
      await act(async () => {
        gate.resolve(true);
        await ended;
      });
      expect(log.indexOf("stop")).toBeGreaterThan(-1);
      expect(log.indexOf("stop")).toBeLessThan(log.indexOf("revoke"));
    });
  });

  describe("waiting to revoke", () => {
    const waitsFor = (name: string, live: EndRoomLive) =>
      it(`does not revoke while ${name}`, async () => {
        setSnapshot(snap({ state: "stopped" }));
        const { result } = mount(live);
        await startEnd(result);
        expect(result.current.phase).toBe("saving");
        expect(endRoom).not.toHaveBeenCalled();
        act(() => result.current.cancel());
      });
    waitsFor("the host's row is missing", liveOf({ segments: [row("g1")] }));
    waitsFor("a guest's row is missing", liveOf({ segments: [row("p_host")] }));
    waitsFor("the last poll predates the stop", liveOf({ segmentsSeq: 0 }));
    waitsFor(
      "the host keeper is finalizing",
      liveOf({ keeper: { settled: false, error: null } }),
    );

    it("does not revoke until a state read has answered, even with every row landed", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const answer = deferred<EndUnsaved | null>();
      fetchUnsaved.mockReturnValue(answer.promise);
      const { result } = mount();
      let ended!: Promise<void>;
      await act(async () => {
        ended = result.current.end();
      });
      expect(endRoom).not.toHaveBeenCalled();
      fetchUnsaved.mockResolvedValue(SAVED);
      await act(async () => {
        answer.resolve(SAVED);
        await ended;
      });
      expect(endRoom).toHaveBeenCalledTimes(1);
    });

    it("keeps waiting when the state read fails", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockRejectedValue(new Error("offline"));
      const { result } = mount();
      await startEnd(result);
      expect(result.current.phase).toBe("saving");
      expect(endRoom).not.toHaveBeenCalled();
      act(() => result.current.cancel());
    });

    it("fails and keeps the room when the server can no longer read it", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockResolvedValue({ kind: "gone" });
      const { result } = mount();
      await startEnd(result);
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe(END_ROOM_COPY.unchecked);
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("fails visibly and keeps the room when the state read never answers", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockReturnValue(new Promise(() => undefined));
      const { result } = mount(liveOf(), true, { readTimeoutMs: 30 });
      await startEnd(result);
      await waitFor(() => expect(result.current.phase).toBe("failed"));
      expect(result.current.error).toBe(END_ROOM_COPY.unchecked);
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("closes the dialog when the stage is left while it is open", async () => {
      setSnapshot(snap({ state: "lobby", take_index: -1 }));
      const { result, unmount } = mount(liveOf(), false);
      await startEnd(result);
      expect(useAskStore.getState().pending).not.toBeNull();
      act(() => unmount());
      expect(useAskStore.getState().pending).toBeNull();
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("does not revoke before the host's own file is reported when this device recorded it", async () => {
      setSnapshot(
        snap({
          state: "stopped",
          takes: [{ ...take(["p_host", "g1"]), segment_reports: { g1: 1 } }],
        }),
      );
      const { result } = mount(
        liveOf({
          segments: [row("g1")],
          keeper: { settled: true, error: null, ran: true },
        }),
      );
      await startEnd(result);
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("saving");
      act(() => result.current.cancel());
    });

    it("fails on a keeper error with no host report and no host row", async () => {
      setSnapshot(
        snap({
          state: "stopped",
          takes: [{ ...take(["p_host", "g1"]), segment_reports: { g1: 1 } }],
        }),
      );
      const { result } = mount(
        liveOf({
          segments: [row("g1")],
          keeper: { settled: true, error: "disk full" },
        }),
      );
      await endNow(result);
      expect(result.current.phase).toBe("failed");
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("ends on the next tap after a state read that timed out", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved
        .mockReturnValueOnce(new Promise(() => undefined))
        .mockResolvedValue(SAVED);
      const { result } = mount(liveOf(), true, { readTimeoutMs: 20 });
      await startEnd(result);
      await waitFor(() => expect(result.current.phase).toBe("failed"));
      await endNow(result);
      expect(endRoom).toHaveBeenCalledTimes(1);
    });

    it("reads the state of this run's session", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount();
      await endNow(result);
      expect(fetchUnsaved).toHaveBeenCalledWith(snap().session_id);
    });

    it("fails instead of waiting when no status poll can run", async () => {
      setSnapshot(snap({ state: "stopped" }));
      refreshSegments.mockReturnValue(null);
      const { result } = mount();
      await startEnd(result);
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe(END_ROOM_COPY.unchecked);
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("holds the cross-surface lock from the tap itself, before any render", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(liveOf({ segmentsSeq: 0 }));
      act(() => {
        void result.current.end();
        expect(useRecordHostStore.getState().endingRoom).toBe(true);
      });
      act(() => result.current.cancel());
      await waitFor(() =>
        expect(useRecordHostStore.getState().endingRoom).toBe(false),
      );
    });

    it("waits for a take the server still counts as unsaved", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockResolvedValue({ takes: 1, saving: 0, stalled: 0 });
      const { result } = mount();
      await startEnd(result);
      expect(endRoom).not.toHaveBeenCalled();
      act(() => result.current.cancel());
    });

    it("goes on once the rows arrive in a later poll", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result, rerender } = mount(
        liveOf({ segments: [row("p_host")], segmentsSeq: 0 }),
      );
      let ended!: Promise<void>;
      await act(async () => {
        ended = result.current.end();
      });
      expect(endRoom).not.toHaveBeenCalled();
      act(() => rerender({ live: liveOf({ segmentsSeq: 5 }) }));
      await act(async () => ended);
      expect(endRoom).toHaveBeenCalledTimes(1);
    });

    it("waits through a slow save with no timeout and no revoke", async () => {
      vi.useFakeTimers();
      setSnapshot(snap());
      const { result } = mount(liveOf({ segments: [row("p_host")] }));
      await startEnd(result);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10 * 60_000);
      });
      expect(result.current.phase).toBe("saving");
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("pauses while the host socket is down and goes on after it returns", async () => {
      setSnapshot(snap({ state: "stopped" }));
      useRecordHostStore.setState({ dropped: true, connected: false });
      const { result } = mount();
      let ended!: Promise<void>;
      await act(async () => {
        ended = result.current.end();
      });
      expect(endRoom).not.toHaveBeenCalled();
      await act(async () => {
        useRecordHostStore.setState({ dropped: false, connected: true });
        await ended;
      });
      expect(endRoom).toHaveBeenCalledTimes(1);
    });

    it("gives up, without revoking, when another room replaces this one", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(liveOf({ segments: [row("p_host")] }));
      await startEnd(result);
      await act(async () =>
        useRecordHostStore.setState({
          snapshot: snap({ state: "stopped", session_id: "other" }),
        }),
      );
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe(
        "The room changed while ending. It is still open.",
      );
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("does not loop when the caller builds a new live object on every render", async () => {
      setSnapshot(snap({ state: "stopped" }));
      let renders = 0;
      const { result } = renderHook(() => {
        renders += 1;
        return useEndRoom({
          live: {
            segments: [row("p_host")],
            segmentsSeq: 9,
            keeper: { settled: true, error: null },
          },
          stop,
          refreshSegments,
          fetchUnsaved: read,
          endRoom,
          ask,
        });
      });
      await startEnd(result);
      expect(result.current.phase).toBe("saving");
      expect(renders).toBeLessThan(20);
      act(() => result.current.cancel());
    });
  });

  describe("the check in the moment of the revoke", () => {
    const readyWithFinalReadPending = async () => {
      setSnapshot(snap({ state: "stopped" }));
      const finalRead = deferred<EndUnsaved | null>();
      fetchUnsaved
        .mockResolvedValueOnce(SAVED)
        .mockImplementationOnce(() => finalRead.promise);
      const hook = mount();
      await startEnd(hook.result);
      expect(endRoom).not.toHaveBeenCalled();
      return { ...hook, finalRead };
    };

    it("does not revoke when the room stopped being ready while the last state read was out", async () => {
      const { result, finalRead } = await readyWithFinalReadPending();
      setSnapshot(
        snap({ state: "stopped", comments: [{ id: "c1" } as never] }),
      );
      await act(async () => finalRead.resolve(SAVED));
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("saving");
      act(() => result.current.cancel());
    });

    it("does not revoke on the last state read's own news of an unsaved take", async () => {
      const { result, finalRead } = await readyWithFinalReadPending();
      await act(async () =>
        finalRead.resolve({ takes: 1, saving: 0, stalled: 0 }),
      );
      expect(endRoom).not.toHaveBeenCalled();
      act(() => result.current.cancel());
    });

    it("does not revoke when Cancel came after the ready verdict", async () => {
      const { result, finalRead } = await readyWithFinalReadPending();
      act(() => result.current.cancel());
      await act(async () => finalRead.resolve(SAVED));
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("idle");
    });
  });

  describe("cancelling", () => {
    it("leaves the room open while saving, and a later end starts over", async () => {
      setSnapshot(snap());
      const { result, rerender } = mount(liveOf({ segments: [row("p_host")] }));
      await startEnd(result);
      expect(result.current.phase).toBe("saving");
      await act(async () => result.current.cancel());
      expect(result.current.phase).toBe("idle");
      await act(async () => rerender({ live: liveOf({ segmentsSeq: 5 }) }));
      expect(endRoom).not.toHaveBeenCalled();
      log.length = 0;
      await endNow(result);
      expect(log).toEqual(["ask", "poll", "revoke"]);
    });

    it("is not offered once the revoke is on its way", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const pending = deferred<EndResult>();
      endRoom.mockImplementationOnce(() => pending.promise);
      const { result } = mount();
      await startEnd(result);
      expect(result.current.phase).toBe("revoking");
      act(() => result.current.cancel());
      act(() => useRecordHostStore.getState().markEnded(snap().session_id));
      await act(async () => pending.resolve({ status: "ended" }));
      expect(result.current.phase).toBe("ended");
    });

    it("can end the room again after Undo brings it back", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount();
      await endNow(result);
      act(() => useRecordHostStore.getState().markEnded(snap().session_id));
      expect(result.current.phase).toBe("ended");
      act(() => {
        useRecordHostStore.getState().liftEnded(snap().session_id);
        useRecordHostStore.getState().setSnapshot(snap({ state: "stopped" }));
      });
      expect(result.current.phase).toBe("idle");
      await endNow(result);
      expect(endRoom).toHaveBeenCalledTimes(2);
    });
  });

  describe("leaving the stage", () => {
    it("abandons the wait and never revokes", async () => {
      setSnapshot(snap());
      const { result, unmount } = mount(liveOf({ segments: [row("p_host")] }));
      await startEnd(result);
      unmount();
      await act(async () => {
        useRecordHostStore.setState({ snapshot: snap({ state: "stopped" }) });
      });
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("does nothing after the dialog is answered", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const gate = deferred<boolean>();
      ask.mockImplementationOnce(() => gate.promise);
      const { result, unmount } = mount();
      await startEnd(result);
      unmount();
      await act(async () => gate.resolve(true));
      expect(stop).not.toHaveBeenCalled();
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("does not revoke when the stop was still running", async () => {
      setSnapshot(snap());
      const pending = deferred<HostCommandOutcome>();
      stop.mockImplementationOnce(() => pending.promise);
      const { result, unmount } = mount();
      await startEnd(result);
      expect(result.current.phase).toBe("stopping");
      unmount();
      await act(async () => pending.resolve({ status: "ok" }));
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("lets a revoke already sent finish", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const pending = deferred<EndResult>();
      endRoom.mockImplementationOnce(() => pending.promise);
      const { result, unmount } = mount();
      await startEnd(result);
      unmount();
      await act(async () => pending.resolve({ status: "ended" }));
      expect(endRoom).toHaveBeenCalledTimes(1);
    });
  });

  describe("while it works", () => {
    it("warns before unload only while stopping or saving", async () => {
      setSnapshot(snap());
      const warned = () => {
        const event = new Event("beforeunload", { cancelable: true });
        window.dispatchEvent(event);
        return event.defaultPrevented;
      };
      const { result } = mount(liveOf({ segments: [row("p_host")] }));
      expect(warned()).toBe(false);
      await startEnd(result);
      expect(warned()).toBe(true);
      await act(async () => result.current.cancel());
      expect(warned()).toBe(false);
    });

    it("holds the room's other doors shut from the stop until it ends or is cancelled", async () => {
      setSnapshot(snap());
      const { result } = mount(liveOf({ segments: [row("p_host")] }));
      expect(useRecordHostStore.getState().endingRoom).toBe(false);
      await startEnd(result);
      expect(useRecordHostStore.getState().endingRoom).toBe(true);
      await act(async () => result.current.cancel());
      expect(useRecordHostStore.getState().endingRoom).toBe(false);
    });
  });

  describe("what the host reads when it cannot end", () => {
    it("points at Record for a recording that failed to land", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(
        liveOf({
          segments: [
            row("p_host"),
            row("g1", { file_ack: true, land_failed: true }),
          ],
        }),
      );
      await endNow(result);
      expect(result.current.error).toBe(
        "A recording didn't save. Fix it in Record, then end the room.",
      );
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("names the host's own recording when the keeper failed, though it counts as settled", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(
        liveOf({
          segments: [row("g1")],
          keeper: { settled: true, error: "disk full" },
        }),
      );
      await endNow(result);
      expect(result.current.error).toBe(
        "Your own recording didn't finish saving. Recover it in Record, then end the room.",
      );
      expect(endRoom).not.toHaveBeenCalled();
    });

    it("says a recording stopped uploading when the server counts one stalled", async () => {
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockResolvedValue({ takes: 1, saving: 0, stalled: 1 });
      const { result } = mount();
      await endNow(result);
      expect(result.current.error).toBe(
        "A recording stopped uploading and can't be saved. Check Record, then end the room.",
      );
      expect(endRoom).not.toHaveBeenCalled();
    });
  });

  describe("a failed revoke", () => {
    const failOnce = () =>
      endRoom.mockResolvedValueOnce({ status: "failed", message: "500" });

    it("keeps the room, says the recording is safe, and retries in one tap", async () => {
      setSnapshot(snap());
      failOnce();
      const { result } = mount();
      await endNow(result);
      expect(result.current.phase).toBe("failed");
      expect(result.current.error).toBe(
        "Couldn't end the room. Your recording is saved. Try again. 500",
      );
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(stop).toHaveBeenCalledTimes(1);
      expect(endRoom).toHaveBeenCalledTimes(2);
      expect(result.current.phase).toBe("ended");
      expect(result.current.error).toBeNull();
    });

    it("asks again when a guest joined since", async () => {
      setSnapshot(snap());
      failOnce();
      const { result } = mount();
      await endNow(result);
      setSnapshot(snap({ state: "stopped", participants: [host, ava, bo] }));
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(2);
      expect(ask.mock.calls[1]?.[0].title).toBe("End room for 2 guests?");
    });

    it("asks again when a new take is running", async () => {
      setSnapshot(snap());
      failOnce();
      const { result } = mount();
      await endNow(result);
      setSnapshot(snap({ state: "recording", take_index: 1 }));
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(2);
    });

    it("shows a refused revoke the same way", async () => {
      setSnapshot(snap({ state: "stopped" }));
      endRoom.mockResolvedValueOnce({
        status: "refused",
        reason: "Undo is still available.",
      });
      const { result } = mount();
      await endNow(result);
      expect(result.current.error).toContain("Undo is still available.");
    });
  });

  describe("a discarded take", () => {
    it("waits for the next take, then ends without asking about the guest who left it", async () => {
      const discarded = (index: number, ids: string[], extra = {}) => ({
        ...take(ids),
        take_index: index,
        ...extra,
      });
      setSnapshot(
        snap({
          state: "stopped",
          take_index: 1,
          participants: [host, { ...ava, connected: false }],
          takes: [
            discarded(0, ["p_host", "g1"], { discarded: true }),
            discarded(1, ["p_host"]),
          ],
        }),
      );
      fetchUnsaved.mockResolvedValue({ takes: 1, saving: 1, stalled: 0 });
      const segments = [row("p_host"), { ...row("p_host"), take_index: 1 }];
      const { result, rerender } = mount(liveOf({ segments, segmentsSeq: 1 }));
      let ended!: Promise<void>;
      await act(async () => {
        ended = result.current.end();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 30));
      });
      expect(endRoom).not.toHaveBeenCalled();
      expect(ask).not.toHaveBeenCalled();
      fetchUnsaved.mockResolvedValue(SAVED);
      act(() => rerender({ live: liveOf({ segments, segmentsSeq: 5 }) }));
      await act(async () => ended);
      expect(ask).not.toHaveBeenCalled();
      expect(endRoom).toHaveBeenCalledTimes(1);
    });
  });

  describe("a participant who left before their recording saved", () => {
    const left = () =>
      snap({
        state: "stopped",
        participants: [host, { ...ava, connected: false }],
      });
    const live = liveOf({ segments: [row("p_host")] });

    it("asks a second time by name and ends without them on yes", async () => {
      setSnapshot(left());
      const { result } = mount(live);
      await endNow(result);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(ask.mock.calls[0]?.[0]).toMatchObject({
        title: "End room with Ava's audio still missing?",
        message:
          "Studio hasn't received all of Ava's audio yet. They may still have a local copy to send later using a recovery link.",
        actionLabel: "End room with audio still missing",
        keepLabel: "Keep room",
        danger: true,
      });
      expect(endRoom).toHaveBeenCalledTimes(1);
    });

    it("leaves the room open when the second question is declined", async () => {
      setSnapshot(left());
      ask.mockResolvedValueOnce(false);
      const { result } = mount(live);
      await endNow(result);
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("idle");
    });

    it("still stops on someone else's stalled recording after the host chose to lose Ava's", async () => {
      setSnapshot(left());
      fetchUnsaved.mockResolvedValue({ takes: 2, saving: 0, stalled: 3 });
      const { result } = mount(live);
      await endNow(result);
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("failed");
    });

    const tick = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });

    it("asks only after the guest has stayed gone for the whole 5 s", async () => {
      vi.useFakeTimers();
      setSnapshot(left());
      const { result } = mount(live, true, { lostGraceMs: undefined });
      await startEnd(result);
      await tick(4900);
      expect(ask).not.toHaveBeenCalled();
      await tick(200);
      expect(ask).toHaveBeenCalledTimes(1);
      act(() => result.current.cancel());
    });

    it("does not ask when the guest's socket drops and comes back within the grace", async () => {
      vi.useFakeTimers();
      setSnapshot(left());
      const { result } = mount(live, true, { lostGraceMs: undefined });
      await startEnd(result);
      await tick(1000);
      setSnapshot(snap({ state: "stopped" }));
      await tick(10_000);
      expect(ask).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("saving");
      act(() => result.current.cancel());
    });

    it("starts the grace over when someone else leaves during it", async () => {
      vi.useFakeTimers();
      const bea = recordParticipant({
        participant_id: "g2",
        display_name: "Bea",
        connected: false,
      });
      const twoGuests = (people: (typeof bea)[]) =>
        snap({
          state: "stopped",
          participants: [host, { ...ava, connected: false }, ...people],
          takes: [take(["p_host", "g1", "g2"])],
        });
      setSnapshot(twoGuests([]));
      const { result } = mount(live, true, { lostGraceMs: undefined });
      await startEnd(result);
      await tick(3000);
      setSnapshot(twoGuests([bea]));
      await tick(2500);
      expect(ask).not.toHaveBeenCalled();
      await tick(5000);
      expect(ask.mock.calls[0]?.[0]).toMatchObject({
        title: "End room with Ava and Bea's audio still missing?",
      });
      act(() => result.current.cancel());
    });

    it("does not end without a guest who came back while the question was open", async () => {
      setSnapshot(left());
      const open = deferred<boolean>();
      ask.mockImplementationOnce(() => open.promise);
      const { result } = mount(live);
      let run!: Promise<void>;
      act(() => {
        run = result.current.end();
      });
      await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
      setSnapshot(snap({ state: "stopped" }));
      fetchUnsaved.mockResolvedValue({ takes: 1, saving: 1, stalled: 0 });
      open.resolve(true);
      await act(async () => {
        await Promise.race([run, new Promise((r) => setTimeout(r, 50))]);
      });
      expect(endRoom).not.toHaveBeenCalled();
      act(() => result.current.cancel());
    });

    it("asks once the guest has stayed gone through the grace", async () => {
      setSnapshot(left());
      const { result } = mount(live, true, { lostGraceMs: 30 });
      await startEnd(result);
      await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
      expect(ask.mock.calls[0]?.[0]).toMatchObject({
        title: "End room with Ava's audio still missing?",
      });
      await waitFor(() => expect(endRoom).toHaveBeenCalledTimes(1));
    });

    describe("a guest the host agreed to lose who comes back", () => {
      const away = (stamp: number, connected = false, ns?: number) =>
        snap({
          state: "stopped",
          server_time_ns: ns,
          participants: [host, { ...ava, connected, connected_wall_ms: stamp }],
        });
      const unlanded = liveOf({
        segments: [row("p_host"), row("g1", { file_ack: false })],
      });
      const secondAsk = () => {
        expect(ask).toHaveBeenCalledTimes(2);
        expect(ask.mock.calls[1]?.[0]).toMatchObject({
          title: "End room with Ava's audio still missing?",
        });
      };

      it("asks again when they rejoin, upload and drop again (live path)", async () => {
        setSnapshot(away(1000));
        ask.mockImplementationOnce(async () => {
          log.push("ask");
          setSnapshot(away(2000, true));
          return true;
        });
        ask.mockResolvedValueOnce(false);
        const { result } = mount(live);
        await startEnd(result);
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
        expect(endRoom).not.toHaveBeenCalled();
        setSnapshot(away(3000));
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
        secondAsk();
        expect(endRoom).not.toHaveBeenCalled();
        await waitFor(() => expect(result.current.phase).toBe("idle"));
      });

      it("asks again for a rejoin and drop no tick saw, from the connect stamp", async () => {
        setSnapshot(away(1000));
        ask.mockImplementationOnce(async () => {
          setSnapshot(away(2500));
          return true;
        });
        ask.mockResolvedValueOnce(false);
        const { result } = mount(unlanded);
        await startEnd(result);
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
        secondAsk();
        expect(endRoom).not.toHaveBeenCalled();
      });

      it("prunes a rejoin seen while the host socket is down, with no stamp to go by", async () => {
        const plain = (connected: boolean) =>
          snap({
            state: "stopped",
            participants: [host, { ...ava, connected }],
          });
        setSnapshot(plain(false));
        ask.mockImplementationOnce(async () => {
          act(() => {
            useRecordHostStore.setState({
              snapshot: plain(true),
              dropped: true,
            });
          });
          return true;
        });
        ask.mockResolvedValueOnce(false);
        const { result } = mount(unlanded);
        await startEnd(result);
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
        act(() => {
          useRecordHostStore.setState({
            snapshot: plain(false),
            dropped: false,
          });
        });
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
        secondAsk();
        expect(endRoom).not.toHaveBeenCalled();
      });

      it("asks again on the retry after a failed revoke when they rejoined and dropped meanwhile (resume path)", async () => {
        setSnapshot(away(1000));
        endRoom.mockResolvedValueOnce({ status: "failed", message: "500" });
        ask.mockResolvedValueOnce(true);
        ask.mockResolvedValueOnce(false);
        const { result } = mount(live);
        await endNow(result);
        expect(result.current.phase).toBe("failed");
        expect(ask).toHaveBeenCalledTimes(1);
        setSnapshot(away(4000));
        await endNow(result);
        secondAsk();
        expect(endRoom).toHaveBeenCalledTimes(1);
        expect(result.current.phase).toBe("idle");
      });

      it("keeps the answer when a snapshot older than the question shows a different stamp while the socket is down", async () => {
        setSnapshot(away(1000, false, 500));
        ask.mockImplementationOnce(async () => {
          act(() => {
            useRecordHostStore.setState({
              snapshot: away(2500, true, 100),
              dropped: true,
            });
          });
          return true;
        });
        const { result } = mount(unlanded);
        await startEnd(result);
        await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
        act(() => {
          useRecordHostStore.setState({
            snapshot: away(1000, false, 600),
            dropped: false,
          });
        });
        await waitFor(() => expect(endRoom).toHaveBeenCalledTimes(1));
        expect(ask).toHaveBeenCalledTimes(1);
      });

      it("control: a guest who stays gone through fresh snapshots is asked once and the retry reuses the answer", async () => {
        setSnapshot(away(1000, false, 500));
        endRoom.mockResolvedValueOnce({ status: "failed", message: "500" });
        const { result } = mount(unlanded);
        await startEnd(result);
        await waitFor(() => expect(endRoom).toHaveBeenCalledTimes(1));
        setSnapshot(away(1000, false, 700));
        await waitFor(() => expect(result.current.phase).toBe("failed"));
        setSnapshot(away(1000, false, 900));
        await endNow(result);
        expect(ask).toHaveBeenCalledTimes(1);
        expect(endRoom).toHaveBeenCalledTimes(2);
        expect(result.current.phase).toBe("ended");
      });
    });

    it("does not ask while a connected guest's audio is still coming", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(live);
      await startEnd(result);
      expect(ask).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("saving");
      act(() => result.current.cancel());
    });
  });
});
