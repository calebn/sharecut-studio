import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { EndResult } from "../stage/hosts/shareFlowContext";
import { deferred } from "../test/deferred";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { useRecordHostStore } from "./hostStore";
import type { RecordSnapshot } from "./types";
import { type EndRoomLive, useEndRoom } from "./useEndRoom";
import type { HostCommandOutcome } from "./useHostRoom";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const ava = recordParticipant({ participant_id: "g1", display_name: "Ava" });

const take = (ids: string[]) => ({
  take_index: 0,
  session_start_wall_ms: 0,
  session_start_iso: "",
  pauses: [],
  consented_participant_ids: ids,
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

const LANDED = [row("p_host"), row("g1")];

type Live = EndRoomLive;
const settledLive = (over: Partial<Live> = {}): Live => ({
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

function mount(live: Live = settledLive()) {
  return renderHook(
    (props: { live: Live }) =>
      useEndRoom({
        live: props.live,
        stop,
        refreshSegments,
        endRoom,
        ask,
      }),
    { initialProps: { live } },
  );
}

const setSnapshot = (next: RecordSnapshot) =>
  act(() => useRecordHostStore.setState({ snapshot: next }));

beforeEach(() => {
  log.length = 0;
  ask.mockReset();
  ask.mockImplementation(async () => {
    log.push("ask");
    return true;
  });
  stop.mockReset();
  stop.mockImplementation(async (): Promise<HostCommandOutcome> => {
    log.push("stop");
    useRecordHostStore.setState({
      snapshot: snap({ state: "stopped" }),
    });
    return { status: "ok" };
  });
  endRoom.mockReset();
  endRoom.mockImplementation(async (): Promise<EndResult> => {
    log.push("revoke");
    return { status: "ended" };
  });
  refreshSegments.mockReset();
  let seq = 0;
  refreshSegments.mockImplementation(() => {
    seq += 1;
    log.push("refresh");
    return seq;
  });
  useRecordHostStore.setState({
    snapshot: null,
    dropped: false,
    connected: true,
    endedSessionId: null,
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useEndRoom", () => {
  it("ends an idle empty room on one tap, with no dialog", async () => {
    setSnapshot(
      recordSnapshot({
        state: "lobby",
        take_index: -1,
        participants: [host],
      }),
    );
    const { result } = mount(settledLive({ segments: [] }));
    await act(() => result.current.end());
    expect(ask).not.toHaveBeenCalled();
    expect(stop).not.toHaveBeenCalled();
    expect(endRoom).toHaveBeenCalledTimes(1);
    expect(endRoom).toHaveBeenCalledWith("sess-1");
    expect(result.current.phase).toBe("ended");
  });

  it("asks when a guest is in the room; Keep touches nothing", async () => {
    setSnapshot(snap({ state: "lobby", take_index: -1 }));
    ask.mockResolvedValueOnce(false);
    const { result } = mount();
    await act(() => result.current.end());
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

  it("reads the guests at the click, not at the render before it", async () => {
    setSnapshot(
      recordSnapshot({
        state: "lobby",
        take_index: -1,
        participants: [host],
      }),
    );
    const { result } = mount(settledLive({ segments: [] }));
    expect(result.current.needsConfirm).toBe(false);
    setSnapshot(
      recordSnapshot({
        state: "lobby",
        take_index: -1,
        participants: [host, ava],
      }),
    );
    expect(result.current.guestCount).toBe(1);
    await act(() => result.current.end());
    expect(ask).toHaveBeenCalledTimes(1);
  });

  it("asks, stops, waits for every condition, and only then revokes", async () => {
    setSnapshot(snap());
    const pollNeeded = settledLive({
      segments: LANDED,
      segmentsSeq: 0,
      keeper: { settled: false, error: null },
    });
    const { result, rerender } = mount(pollNeeded);
    let ended!: Promise<void>;
    await act(async () => {
      ended = result.current.end();
    });
    expect(log).toEqual(["ask", "stop", "refresh"]);
    expect(result.current.phase).toBe("saving");
    expect(endRoom).not.toHaveBeenCalled();

    // Rows from before the stop's poll and a keeper still finalizing: not yet.
    rerender({
      live: { ...pollNeeded, keeper: { settled: true, error: null } },
    });
    expect(endRoom).not.toHaveBeenCalled();
    expect(result.current.waitingOn).toBe("Checking what has saved.");

    // The poll that postdates the stop answers.
    act(() =>
      rerender({
        live: {
          ...pollNeeded,
          segmentsSeq: 1,
          keeper: { settled: true, error: null },
        },
      }),
    );
    await act(async () => ended);
    expect(log).toEqual(["ask", "stop", "refresh", "revoke"]);
    expect(result.current.phase).toBe("ended");
  });

  it("never revokes while any one condition is missing, checking each alone", async () => {
    setSnapshot(snap());
    const good = settledLive({ segmentsSeq: 1 });
    const cases: [string, Live][] = [
      ["host row absent", { ...good, segments: [row("g1")] }],
      ["guest row absent", { ...good, segments: [row("p_host")] }],
      ["poll before stop", { ...good, segmentsSeq: 0 }],
      [
        "keeper finalizing",
        { ...good, keeper: { settled: false, error: null } },
      ],
    ];
    for (const [, live] of cases) {
      endRoom.mockClear();
      useRecordHostStore.setState({ snapshot: snap() });
      const { result, unmount } = mount(live);
      await act(async () => {
        void result.current.end();
      });
      expect(result.current.phase).toBe("saving");
      expect(endRoom).not.toHaveBeenCalled();
      act(() => result.current.cancel());
      unmount();
    }
  });

  it("reads the live store at the revoke, not the values the wait saw", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const gate = deferred<boolean>();
    ask.mockImplementationOnce(() => gate.promise);
    const { result } = mount(settledLive({ segmentsSeq: 1 }));
    let ended!: Promise<void>;
    await act(async () => {
      ended = result.current.end();
    });
    // A new take starts while the dialog is open: the stop must run, not be skipped.
    setSnapshot(snap({ state: "recording" }));
    await act(async () => {
      gate.resolve(true);
      await ended;
    });
    expect(log).toContain("stop");
    expect(log.indexOf("stop")).toBeLessThan(log.indexOf("revoke"));
  });

  it("surfaces a refused stop, revokes nothing and re-arms", async () => {
    setSnapshot(snap());
    stop.mockResolvedValueOnce({ status: "disabled", reason: "No room." });
    const { result } = mount();
    await act(() => result.current.end());
    expect(result.current.phase).toBe("failed");
    expect(result.current.failure).toBe("stop");
    expect(result.current.error).toContain("Couldn't stop the take");
    expect(result.current.error).toContain("No room.");
    expect(endRoom).not.toHaveBeenCalled();
    expect(result.current.busy).toBe(false);
    // Armed again: a second tap asks again and stops.
    stop.mockImplementationOnce(async () => {
      useRecordHostStore.setState({ snapshot: snap({ state: "stopped" }) });
      return { status: "ok" };
    });
    await act(() => result.current.end());
    expect(endRoom).toHaveBeenCalledTimes(1);
  });

  it("surfaces a failed stop with its message", async () => {
    setSnapshot(snap());
    stop.mockResolvedValueOnce({ status: "error", message: "Offline." });
    const { result } = mount();
    await act(() => result.current.end());
    expect(result.current.error).toContain("Offline.");
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("waits through a slow save with no timeout and no revoke", async () => {
    vi.useFakeTimers();
    setSnapshot(snap());
    const { result } = mount(settledLive({ segments: [row("p_host")] }));
    await act(async () => {
      void result.current.end();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10 * 60_000);
    });
    expect(result.current.phase).toBe("saving");
    expect(result.current.progress).toEqual({ saved: 1, owed: 2 });
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("cancels while saving: the room stays open and a later end starts over", async () => {
    setSnapshot(snap());
    const { result, rerender } = mount(
      settledLive({ segments: [row("p_host")] }),
    );
    await act(async () => {
      void result.current.end();
    });
    expect(result.current.phase).toBe("saving");
    await act(async () => result.current.cancel());
    expect(result.current.phase).toBe("idle");
    expect(endRoom).not.toHaveBeenCalled();
    // The late rows arrive after the cancel: nothing revokes by itself.
    await act(async () => rerender({ live: settledLive({ segmentsSeq: 5 }) }));
    expect(endRoom).not.toHaveBeenCalled();
    // The take is stopped now; the next end asks again, skips the stop and finishes.
    log.length = 0;
    await act(() => result.current.end());
    expect(log).toEqual(["ask", "refresh", "revoke"]);
    expect(result.current.phase).toBe("ended");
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
        endRoom,
        ask,
      });
    });
    await act(async () => {
      void result.current.end();
    });
    expect(result.current.phase).toBe("saving");
    expect(renders).toBeLessThan(20);
    act(() => result.current.cancel());
  });

  it("latches a land_failed row and points at recovery without revoking", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const { result } = mount(
      settledLive({
        segments: [
          row("p_host"),
          row("g1", { file_ack: true, land_failed: true }),
        ],
      }),
    );
    await act(() => result.current.end());
    expect(result.current.phase).toBe("failed");
    expect(result.current.failure).toBe("unsaved");
    expect(result.current.error).toContain("Fix it in Record");
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("latches a keeper error even though the keeper counts as settled", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const { result } = mount(
      settledLive({ keeper: { settled: true, error: "disk full" } }),
    );
    await act(() => result.current.end());
    expect(result.current.phase).toBe("failed");
    expect(result.current.failure).toBe("unsaved");
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("pauses the wait while the host socket is down and goes on after it returns", async () => {
    setSnapshot(snap({ state: "stopped" }));
    useRecordHostStore.setState({ dropped: true, connected: false });
    const { result } = mount(settledLive({ segmentsSeq: 1 }));
    let ended!: Promise<void>;
    await act(async () => {
      ended = result.current.end();
    });
    expect(result.current.waitingOn).toBe("Reconnecting to the room.");
    expect(endRoom).not.toHaveBeenCalled();
    await act(async () => {
      useRecordHostStore.setState({ dropped: false, connected: true });
      await ended;
    });
    expect(endRoom).toHaveBeenCalledTimes(1);
  });

  it("revoke fails, then one tap retries without asking or stopping again", async () => {
    setSnapshot(snap());
    endRoom.mockResolvedValueOnce({ status: "failed", message: "500" });
    const { result } = mount();
    await act(() => result.current.end());
    expect(result.current.phase).toBe("failed");
    expect(result.current.failure).toBe("revoke");
    expect(result.current.error).toContain("Your recording is saved");
    expect(ask).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalledTimes(1);
    await act(() => result.current.end());
    expect(ask).toHaveBeenCalledTimes(1);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(endRoom).toHaveBeenCalledTimes(2);
    expect(result.current.phase).toBe("ended");
    expect(result.current.error).toBeNull();
  });

  it("shows a refused revoke the way it shows a failed one", async () => {
    setSnapshot(snap({ state: "stopped" }));
    endRoom.mockResolvedValueOnce({
      status: "refused",
      reason: "Undo is still available.",
    });
    const { result } = mount();
    await act(() => result.current.end());
    expect(result.current.failure).toBe("revoke");
    expect(result.current.error).toContain("Undo is still available.");
  });

  it("counts a revoke that finds the room already gone as ended", async () => {
    // The 404 is turned into "ended" by the revoke path; the hook just takes it as ended.
    setSnapshot(snap({ state: "stopped" }));
    endRoom.mockResolvedValueOnce({ status: "ended" });
    const { result } = mount();
    await act(() => result.current.end());
    expect(result.current.phase).toBe("ended");
  });

  it("ignores a second tap while an end is running", async () => {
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

  it("abandons the wait on unmount and never revokes", async () => {
    setSnapshot(snap());
    const { result, unmount } = mount(
      settledLive({ segments: [row("p_host")] }),
    );
    await act(async () => {
      void result.current.end();
    });
    unmount();
    await act(async () => {
      useRecordHostStore.setState({ snapshot: snap({ state: "stopped" }) });
    });
    expect(endRoom).not.toHaveBeenCalled();
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("abandons on unmount while the dialog is open", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const gate = deferred<boolean>();
    ask.mockImplementationOnce(() => gate.promise);
    const { result, unmount } = mount();
    await act(async () => {
      void result.current.end();
    });
    unmount();
    await act(async () => gate.resolve(true));
    expect(stop).not.toHaveBeenCalled();
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("abandons on unmount while the stop is in flight", async () => {
    setSnapshot(snap());
    const pending = deferred<HostCommandOutcome>();
    stop.mockImplementationOnce(() => pending.promise);
    const { result, unmount } = mount();
    await act(async () => {
      void result.current.end();
    });
    expect(result.current.phase).toBe("stopping");
    unmount();
    await act(async () => pending.resolve({ status: "ok" }));
    expect(endRoom).not.toHaveBeenCalled();
  });

  it("lets a revoke already sent finish after unmount", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const pending = deferred<EndResult>();
    endRoom.mockImplementationOnce(() => pending.promise);
    const { result, unmount } = mount();
    await act(async () => {
      void result.current.end();
    });
    expect(result.current.phase).toBe("revoking");
    unmount();
    await act(async () => pending.resolve({ status: "ended" }));
    expect(endRoom).toHaveBeenCalledTimes(1);
  });

  it("does not offer Cancel past the point of no return", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const pending = deferred<EndResult>();
    endRoom.mockImplementationOnce(() => pending.promise);
    const { result } = mount();
    await act(async () => {
      void result.current.end();
    });
    act(() => result.current.cancel());
    await act(async () => pending.resolve({ status: "ended" }));
    expect(result.current.phase).toBe("ended");
  });

  it("warns before unload only while stopping or saving", async () => {
    setSnapshot(snap());
    const event = () => {
      const e = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    const { result } = mount(settledLive({ segments: [row("p_host")] }));
    expect(event()).toBe(false);
    await act(async () => {
      void result.current.end();
    });
    expect(result.current.phase).toBe("saving");
    expect(event()).toBe(true);
    await act(async () => result.current.cancel());
    expect(event()).toBe(false);
  });

  it("fails without revoking when another room replaces this one mid-wait", async () => {
    setSnapshot(snap({ state: "stopped" }));
    const { result } = mount(settledLive({ segments: [row("p_host")] }));
    await act(async () => {
      void result.current.end();
    });
    await act(async () =>
      useRecordHostStore.setState({
        snapshot: snap({ state: "stopped", session_id: "other" }),
      }),
    );
    expect(result.current.phase).toBe("failed");
    expect(result.current.failure).toBe("changed");
    expect(endRoom).not.toHaveBeenCalled();
  });

  describe("a participant owed audio who has disconnected", () => {
    const gone = () =>
      snap({
        state: "stopped",
        participants: [host, { ...ava, connected: false }],
      });
    const live = settledLive({ segments: [row("p_host")], segmentsSeq: 1 });

    it("asks a second time by name and ends without them only on yes", async () => {
      setSnapshot(gone());
      ask.mockResolvedValueOnce(true);
      const { result } = mount(live);
      await act(() => result.current.end());
      // Nobody connected and the take is stopped: the only question is the one about Ava.
      expect(ask).toHaveBeenCalledTimes(1);
      expect(ask.mock.calls[0]?.[0]).toMatchObject({
        title: "End room without Ava's audio?",
        actionLabel: "End room and lose Ava's audio",
        keepLabel: "Keep room",
        danger: true,
      });
      expect(endRoom).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("ended");
    });

    it("leaves the room open when the second confirm is declined", async () => {
      setSnapshot(gone());
      ask.mockResolvedValueOnce(false);
      const { result } = mount(live);
      await act(() => result.current.end());
      expect(endRoom).not.toHaveBeenCalled();
      expect(result.current.phase).toBe("idle");
    });

    it("does not ask at all while a connected guest's audio is still coming", async () => {
      setSnapshot(snap({ state: "stopped" }));
      const { result } = mount(live);
      await act(async () => {
        void result.current.end();
      });
      expect(ask).toHaveBeenCalledTimes(1);
      expect(result.current.phase).toBe("saving");
      act(() => result.current.cancel());
    });
  });
});
