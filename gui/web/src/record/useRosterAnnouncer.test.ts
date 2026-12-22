import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react";
import { createElement, Suspense, startTransition, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { MARKER_BODY } from "./liveCommentQueue";
import type { RecordSnapshot } from "./types";
import {
  useHostRosterAnnouncer,
  useLookingInAnnouncer,
  useRosterAnnouncer,
} from "./useRosterAnnouncer";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const me = recordParticipant({ participant_id: "p_g", display_name: "Ava" });
const sam = recordParticipant({ participant_id: "p_s", display_name: "Sam" });
const pat = recordParticipant({
  participant_id: "p_p",
  role: "producer",
  display_name: "Pat",
});

const room = (
  participants = [host, me],
  comments: RecordSnapshot["comments"] = [],
) => recordSnapshot({ participants, comments });

const comment = (id: string, author: string, body: string) => ({
  id,
  take_index: 0,
  recording_ms: 900,
  pressed_wall_ms: 900,
  author,
  body,
});

function setup(snapshot: RecordSnapshot | null, meId: string | null = "p_g") {
  return renderHook(
    (props: { snapshot: RecordSnapshot | null; meId: string | null }) =>
      useRosterAnnouncer(props.snapshot, props.meId),
    { initialProps: { snapshot, meId } },
  );
}

/** The one-minute room-tone round, 50 s left. */
const counting = (snapshot: RecordSnapshot): RecordSnapshot => ({
  ...snapshot,
  room_tone: {
    round: 1,
    requested_wall_ms: 0,
    duration_ms: 60000,
    participant_ids: [],
  },
  countdown_left_ms: 50000,
});

describe("useRosterAnnouncer", () => {
  it("is silent for who is already in the room", () => {
    const { result } = setup(room([host, me, sam]));
    expect(result.current.text).toBe("");
  });

  it("announces a join and a leave", () => {
    const { result, rerender } = setup(room());
    rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
    expect(result.current.text).toBe("Sam joined");
    rerender({ snapshot: room([host, me]), meId: "p_g" });
    expect(result.current.text).toBe("Sam left");
  });

  it("counts a dropped connection and a removal as leaving", () => {
    const { result, rerender } = setup(room([host, me, sam, pat]));
    rerender({
      snapshot: room([host, me, { ...sam, connected: false }, pat]),
      meId: "p_g",
    });
    expect(result.current.text).toBe("Sam left");
    rerender({
      snapshot: room([
        host,
        me,
        { ...sam, connected: false },
        { ...pat, removed: true },
      ]),
      meId: "p_g",
    });
    expect(result.current.text).toBe("Pat left");
  });

  it("says every change in one snapshot, and keeps names after someone goes", () => {
    const { result, rerender } = setup(room([host, me, sam]));
    rerender({ snapshot: room([me, pat]), meId: "p_g" });
    expect(result.current.text).toBe("Pat joined. Hana left. Sam left");
  });

  it("never announces the viewer's own arrival or departure", () => {
    const { result, rerender } = setup(room([host]));
    rerender({ snapshot: room([host, me]), meId: "p_g" });
    expect(result.current.text).toBe("");
  });

  it("waits for the viewer's identity before taking its baseline", () => {
    const { result, rerender } = setup(room([host, me]), null);
    rerender({ snapshot: room([host, me]), meId: "p_g" });
    rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
    expect(result.current.text).toBe("Sam joined");
  });

  it("reads what someone else wrote, not how many there are", () => {
    const first = comment("c1", "p_host", "Earlier note");
    const { result, rerender } = setup(room([host, me], [first]));
    expect(result.current.text).toBe("");
    rerender({
      snapshot: room(
        [host, me],
        [
          first,
          comment("c2", "p_host", "Retake that"),
          comment("c3", "p_g", "Mine"),
        ],
      ),
      meId: "p_g",
    });
    expect(result.current.text).toBe("Hana: Retake that");
  });

  it("stays quiet about saved takes' comments that appear all at once", () => {
    const { result, rerender } = setup(room());
    const saved = { ...comment("c1", "p_host", "Earlier note"), landed: true };
    rerender({ snapshot: room([host, me], [saved]), meId: "p_g" });
    expect(result.current.text).toBe("");
    rerender({
      snapshot: room([host, me], [saved, comment("c2", "p_host", "Now")]),
      meId: "p_g",
    });
    expect(result.current.text).toBe("Hana: Now");
  });

  it("describes a marker rather than reading its placeholder", () => {
    const { result, rerender } = setup(room());
    rerender({
      snapshot: room([host, me], [comment("c1", "p_host", MARKER_BODY)]),
      meId: "p_g",
    });
    expect(result.current.text).toBe("Hana added a marker");
  });

  it("retains history and its line through missing snapshots and identity", () => {
    const { result, rerender } = setup(room());
    rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
    expect(result.current.text).toBe("Sam joined");
    rerender({ snapshot: null, meId: null });
    expect(result.current.text).toBe("Sam joined");
    rerender({ snapshot: room([host, me, sam, pat]), meId: null });
    expect(result.current.text).toBe("Sam joined");
    rerender({ snapshot: room([host, me, sam, pat]), meId: "p_g" });
    expect(result.current.text).toBe("Pat joined");
  });

  it("remembers a silent rename for a later departure", () => {
    const { result, rerender } = setup(room([host, me, sam]));
    rerender({
      snapshot: room([host, me, { ...sam, display_name: "Samuel" }]),
      meId: "p_g",
    });
    expect(result.current.text).toBe("");
    rerender({ snapshot: room(), meId: "p_g" });
    expect(result.current.text).toBe("Samuel left");
  });

  it("preserves duplicate new comment rows and then remembers their id", () => {
    const { result, rerender } = setup(room());
    const comments = [
      comment("same", "p_host", "First"),
      comment("same", "p_host", "Second"),
    ];
    rerender({ snapshot: room([host, me], comments), meId: "p_g" });
    expect(result.current.text).toBe("Hana: First. Hana: Second");
    rerender({ snapshot: room([host, me], comments), meId: "p_g" });
    expect(result.current.text).toBe("Hana: First. Hana: Second");
    rerender({ snapshot: room([host, me, sam], comments), meId: "p_g" });
    expect(result.current.text).toBe("Sam joined");
  });

  it("keeps history while changing the viewer identity", () => {
    const snapshot = room([host, me, sam]);
    const { result, rerender } = setup(snapshot);
    rerender({ snapshot, meId: "p_s" });
    expect(result.current.text).toBe("Ava joined. Sam left");
  });

  it("converges with a fresh value-equal snapshot on each render", () => {
    const { result, rerender } = renderHook(
      ({ joined }) =>
        useRosterAnnouncer(room(joined ? [host, me, sam] : [host, me]), "p_g"),
      { initialProps: { joined: false } },
    );
    expect(result.current.text).toBe("");
    rerender({ joined: true });
    expect(result.current.text).toBe("Sam joined");
    rerender({ joined: true });
    expect(result.current.text).toBe("Sam joined");
  });

  it("does not remember a positively attempted abandoned roster", async () => {
    const baseline = room();
    const attempted = vi.fn();
    const pending = new Promise<never>(() => {});
    function Observation({
      snapshot,
      suspend,
    }: {
      snapshot: RecordSnapshot;
      suspend: boolean;
    }) {
      const line = useRosterAnnouncer(snapshot, "p_g").text;
      if (suspend) {
        attempted();
        throw pending;
      }
      return createElement("output", null, line || "Silent");
    }
    function Harness() {
      const [input, setInput] = useState({
        snapshot: baseline,
        suspend: false,
      });
      return createElement(
        "div",
        null,
        createElement(
          "button",
          {
            onClick: () =>
              startTransition(() =>
                setInput({ snapshot: room([host, me, sam]), suspend: true }),
              ),
          },
          "Tentative join",
        ),
        createElement(
          "button",
          { onClick: () => setInput({ snapshot: baseline, suspend: false }) },
          "Keep baseline",
        ),
        createElement(
          Suspense,
          { fallback: createElement("p", null, "Pending observation") },
          createElement(Observation, input),
        ),
      );
    }
    render(createElement(Harness));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Tentative join" }));
    });
    expect(attempted).toHaveBeenCalled();
    expect(screen.queryByText("Pending observation")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep baseline" }));
    expect(screen.getByRole("status")).toHaveTextContent("Silent");
  });

  it("stays silent without a snapshot", () => {
    const { result } = setup(null);
    expect(result.current.text).toBe("");
  });
  describe("someone looking in", () => {
    const LINE = "Someone with the producer link is looking in";
    const at = (
      watchers: number | undefined,
      state: RecordSnapshot["state"] = "lobby",
      session_id = "room1",
    ) =>
      recordSnapshot({
        participants: [host, me],
        watchers,
        state,
        session_id,
      });

    it("announces the first rise from none in the lobby, once", () => {
      const { result, rerender } = setup(at(0));
      rerender({ snapshot: at(1), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
      rerender({ snapshot: at(0), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
      rerender({ snapshot: at(2), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
    });

    it("announces a rise in a stopped room, and from a server that sends no count", () => {
      const { result, rerender } = setup(at(undefined, "stopped"));
      rerender({ snapshot: at(3, "stopped"), meId: "p_g" });
      expect(result.current.text).toBe(
        "3 people with the producer link are looking in",
      );
    });

    it("is silent about who is already looking in on first render", () => {
      const { result, rerender } = setup(at(1));
      expect(result.current.text).toBe("");
      rerender({ snapshot: at(2), meId: "p_g" });
      expect(result.current.text).toBe("");
    });

    it("moves the sequence only for a looking-in arrival, not for a join, a comment or a change of count", () => {
      const { result, rerender } = setup(at(0));
      expect(result.current.seq).toBe(0);
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      expect(result.current.text).toBe("Sam joined");
      expect(result.current.seq).toBe(0);
      rerender({ snapshot: at(1), meId: "p_g" });
      expect(result.current.seq).toBe(1);
      rerender({ snapshot: at(3), meId: "p_g" });
      expect(result.current.seq).toBe(1);
      rerender({
        snapshot: { ...at(3), comments: [comment("c1", "p_s", "Nice take")] },
        meId: "p_g",
      });
      expect(result.current.text).toBe("Sam: Nice take");
      expect(result.current.seq).toBe(1);
      rerender({ snapshot: at(0), meId: "p_g" });
      expect(result.current.seq).toBe(1);
      rerender({ snapshot: at(0, "lobby", "room2"), meId: "p_g" });
      rerender({ snapshot: at(1, "lobby", "room2"), meId: "p_g" });
      expect(result.current.seq).toBe(2);
    });

    it("stays silent while recording or paused", () => {
      const { result, rerender } = setup(at(0, "recording"));
      rerender({ snapshot: at(1, "recording"), meId: "p_g" });
      expect(result.current.text).toBe("");
      rerender({ snapshot: at(0, "paused"), meId: "p_g" });
      rerender({ snapshot: at(1, "paused"), meId: "p_g" });
      expect(result.current.text).toBe("");
    });

    it("holds an arrival during the room-tone countdown and speaks it at the next update after the countdown", () => {
      const { result, rerender } = setup(at(0));
      rerender({ snapshot: counting(at(1)), meId: "p_g" });
      expect(result.current.text).toBe("");
      rerender({ snapshot: counting(at(1)), meId: "p_g" });
      expect(result.current.text).toBe("");
      // The server keeps room_tone set once the round is over.
      rerender({
        snapshot: { ...counting(at(1)), countdown_left_ms: 0 },
        meId: "p_g",
      });
      expect(result.current.text).toBe(LINE);
    });

    it("stays silent on a leave and on a change from one to more", () => {
      const { result, rerender } = setup(at(0));
      rerender({ snapshot: at(1), meId: "p_g" });
      rerender({ snapshot: at(2), meId: "p_g" });
      rerender({ snapshot: at(1), meId: "p_g" });
      rerender({ snapshot: at(0), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
    });

    it("announces a lobby rise after a rise that was seen during a take", () => {
      const { result, rerender } = setup(at(0, "recording"));
      rerender({ snapshot: at(1, "recording"), meId: "p_g" });
      expect(result.current.text).toBe("");
      rerender({ snapshot: at(0, "lobby"), meId: "p_g" });
      rerender({ snapshot: at(1, "lobby"), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
    });

    it.each([-1, 2.5, 100, Number.NaN, "2"])(
      "is silent for a count that is not a count: %s",
      (bad) => {
        const { result, rerender } = setup(at(0));
        rerender({
          snapshot: at(bad as unknown as number),
          meId: "p_g",
        });
        expect(result.current.text).toBe("");
      },
    );

    it("announces again for a new room, not for a second rise in the same one", () => {
      const { result, rerender } = setup(at(0));
      rerender({ snapshot: at(1), meId: "p_g" });
      rerender({ snapshot: at(0), meId: "p_g" });
      rerender({ snapshot: at(2), meId: "p_g" });
      expect(result.current.text).toBe(LINE);
      rerender({ snapshot: at(0, "lobby", "room2"), meId: "p_g" });
      rerender({ snapshot: at(3, "lobby", "room2"), meId: "p_g" });
      expect(result.current.text).toBe(
        "3 people with the producer link are looking in",
      );
    });
  });
});

describe("useLookingInAnnouncer", () => {
  const LINE = "Someone with the producer link is looking in";
  const at = (
    watchers: number,
    state: RecordSnapshot["state"] = "lobby",
    session_id = "room1",
  ) => recordSnapshot({ watchers, state, session_id });
  const setupHost = (snapshot: RecordSnapshot | null) =>
    renderHook(({ snapshot }) => useLookingInAnnouncer(snapshot), {
      initialProps: { snapshot },
    });

  it("is silent without a snapshot and about who is already looking in", () => {
    const { result, rerender } = setupHost(null);
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(1) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(2) });
    expect(result.current.text).toBe("");
  });

  it("announces the first rise in the lobby, once, and says nothing about people", () => {
    const { result, rerender } = setupHost(at(0));
    rerender({ snapshot: at(1) });
    expect(result.current.text).toBe(LINE);
    rerender({ snapshot: at(0) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(3) });
    expect(result.current.text).toBe("");
  });

  it("announces the first arrival in each room, even when the words repeat, and clears the note between", () => {
    const { result, rerender } = setupHost(at(0));
    rerender({ snapshot: at(1) });
    expect(result.current.text).toBe(LINE);
    rerender({ snapshot: at(0) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(0, "lobby", "room2") });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(1, "lobby", "room2") });
    expect(result.current.text).toBe(LINE);
  });

  it("announces a new room's arrival when the last room ended with someone looking in", () => {
    const { result, rerender } = setupHost(at(0));
    rerender({ snapshot: at(1) });
    rerender({ snapshot: at(1, "lobby", "room2") });
    expect(result.current.text).toBe(LINE);
    rerender({ snapshot: at(2, "recording", "room3") });
    expect(result.current.text).toBe("");
  });

  it("holds an arrival during the room-tone countdown and speaks it at the next update after the countdown", () => {
    const { result, rerender } = setupHost(at(0));
    rerender({ snapshot: counting(at(1)) });
    expect(result.current.text).toBe("");
    // The server keeps room_tone set once the round is over.
    rerender({ snapshot: { ...counting(at(1)), countdown_left_ms: 0 } });
    expect(result.current.text).toBe(LINE);
  });

  it("moves the sequence only when a line is spoken", () => {
    const { result, rerender } = setupHost(at(0));
    expect(result.current.seq).toBe(0);
    rerender({ snapshot: at(1) });
    expect(result.current.seq).toBe(1);
    rerender({ snapshot: at(1) });
    expect(result.current.seq).toBe(1);
    rerender({ snapshot: at(3) });
    expect(result.current.seq).toBe(1);
    rerender({
      snapshot: recordSnapshot({
        watchers: 3,
        session_id: "room1",
        participants: [recordParticipant({ participant_id: "p_x" })],
      }),
    });
    expect(result.current.seq).toBe(1);
    rerender({ snapshot: at(3, "stopped") });
    expect(result.current.seq).toBe(1);
    rerender({ snapshot: at(0, "stopped") });
    expect(result.current.seq).toBe(1);
    rerender({ snapshot: at(0, "lobby", "room2") });
    rerender({ snapshot: at(1, "lobby", "room2") });
    expect(result.current.seq).toBe(2);
  });

  it("holds its tongue during a take, then announces a lobby rise", () => {
    const { result, rerender } = setupHost(at(0, "recording"));
    rerender({ snapshot: at(1, "recording") });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at(0, "lobby") });
    rerender({ snapshot: at(2, "lobby") });
    expect(result.current.text).toBe(
      "2 people with the producer link are looking in",
    );
  });

  it("ignores a count that is not a count", () => {
    const { result, rerender } = setupHost(at(0));
    rerender({ snapshot: at(2.5) });
    rerender({ snapshot: at(-3) });
    expect(result.current.text).toBe("");
  });
});

describe("useHostRosterAnnouncer", () => {
  const at = (participants = [host, me], patch: Partial<RecordSnapshot> = {}) =>
    recordSnapshot({ participants, session_id: "room1", ...patch });
  const setupHost = (snapshot: RecordSnapshot | null) =>
    renderHook(({ snapshot }) => useHostRosterAnnouncer(snapshot), {
      initialProps: { snapshot },
    });

  it("is silent for the first roster and for a missing snapshot", () => {
    const { result, rerender } = setupHost(null);
    expect(result.current.text).toBe("");
    rerender({ snapshot: at([host, me, sam, pat]) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: null });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at([host, me, sam, pat]) });
    expect(result.current.text).toBe("");
  });

  it("keeps the roster across a missing snapshot", () => {
    const { result, rerender } = setupHost(at([host, me, sam, pat]));
    rerender({ snapshot: null });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at([host, me, sam]) });
    expect(result.current).toEqual({ text: "Pat left", seq: 1 });
  });

  it("announces a producer and a guest joining and leaving", () => {
    const { result, rerender } = setupHost(at());
    rerender({ snapshot: at([host, me, pat]) });
    expect(result.current.text).toBe("Pat joined");
    rerender({ snapshot: at([host, me]) });
    expect(result.current.text).toBe("Pat left");
    rerender({ snapshot: at([host, me, sam]) });
    expect(result.current.text).toBe("Sam joined");
    rerender({ snapshot: at([host, sam]) });
    expect(result.current.text).toBe("Ava left");
  });

  it("counts a dropped connection and a removal as leaving", () => {
    const { result, rerender } = setupHost(at([host, me, sam, pat]));
    rerender({
      snapshot: at([
        host,
        me,
        { ...sam, connected: false },
        { ...pat, removed: true },
      ]),
    });
    expect(result.current.text).toBe("Sam left. Pat left");
  });

  it("never speaks the host's own row", () => {
    const { result, rerender } = setupHost(at([me]));
    rerender({ snapshot: at([host, me]) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at([{ ...host, connected: false }, me]) });
    expect(result.current.text).toBe("");
    rerender({ snapshot: at([me]) });
    expect(result.current.text).toBe("");
    expect(result.current.seq).toBe(0);
  });

  it("speaks while recording and during the room-tone countdown", () => {
    const { result, rerender } = setupHost(at([host, me, pat]));
    rerender({ snapshot: at([host, me], { state: "recording" }) });
    expect(result.current.text).toBe("Pat left");
    rerender({ snapshot: counting(at([host, me, sam], { state: "lobby" })) });
    expect(result.current.text).toBe("Sam joined");
  });

  it("says nothing about comments or people looking in", () => {
    const { result, rerender } = setupHost(at([host, me], { watchers: 0 }));
    rerender({
      snapshot: at([host, me], {
        state: "lobby",
        watchers: 2,
        comments: [comment("c1", "p_g", "nice")],
      }),
    });
    expect(result.current.text).toBe("");
    expect(result.current.seq).toBe(0);
  });

  it("takes a silent first roster for a new room", () => {
    const { result, rerender } = setupHost(at([host, me, pat]));
    rerender({ snapshot: at([host, me]) });
    expect(result.current).toEqual({ text: "Pat left", seq: 1 });
    rerender({
      snapshot: at([host, sam], { session_id: "room2" }),
    });
    expect(result.current).toEqual({ text: "", seq: 1 });
    rerender({ snapshot: at([host], { session_id: "room2" }) });
    expect(result.current.text).toBe("Sam left");
  });

  it("moves the sequence on every spoken line, even when the words repeat", () => {
    const { result, rerender } = setupHost(at([host, me, sam]));
    expect(result.current.seq).toBe(0);
    rerender({ snapshot: at([host, me]) });
    expect(result.current).toEqual({ text: "Sam left", seq: 1 });
    rerender({ snapshot: at([host, me], { watchers: 1 }) });
    expect(result.current).toEqual({ text: "Sam left", seq: 1 });
    rerender({ snapshot: at([host, me, sam]) });
    expect(result.current.seq).toBe(2);
    rerender({ snapshot: at([host, me]) });
    expect(result.current).toEqual({ text: "Sam left", seq: 3 });
  });
});

describe("roster text clears after it has been spoken", () => {
  const hostAt = (participants = [host, me]) =>
    recordSnapshot({ participants, session_id: "room1" });

  it("clears the guest's line 5 s after it was announced, without a new announcement", () => {
    vi.useFakeTimers();
    try {
      const { result, rerender } = setup(room());
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      expect(result.current.text).toBe("Sam joined");
      act(() => {
        vi.advanceTimersByTime(4999);
      });
      expect(result.current.text).toBe("Sam joined");
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(result.current.text).toBe("");
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      expect(result.current.text).toBe("");
    } finally {
      vi.useRealTimers();
    }
  });

  it("restarts the guest's clock when a new change lands inside the window", () => {
    vi.useFakeTimers();
    try {
      const { result, rerender } = setup(room());
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      act(() => {
        vi.advanceTimersByTime(3000);
      });
      rerender({ snapshot: room([host, me]), meId: "p_g" });
      expect(result.current.text).toBe("Sam left");
      act(() => {
        vi.advanceTimersByTime(3000);
      });
      expect(result.current.text).toBe("Sam left");
      act(() => {
        vi.advanceTimersByTime(2000);
      });
      expect(result.current.text).toBe("");
    } finally {
      vi.useRealTimers();
    }
  });

  it("announces again after clearing when the words repeat", () => {
    vi.useFakeTimers();
    try {
      const { result, rerender } = setup(room([host, me, sam]));
      rerender({ snapshot: room(), meId: "p_g" });
      act(() => {
        vi.advanceTimersByTime(5000);
      });
      expect(result.current.text).toBe("");
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      rerender({ snapshot: room(), meId: "p_g" });
      expect(result.current.text).toBe("Sam left");
    } finally {
      vi.useRealTimers();
    }
  });

  it("clears the host's line after 5 s and restarts on a new change", () => {
    vi.useFakeTimers();
    try {
      const { result, rerender } = renderHook(
        ({ snapshot }) => useHostRosterAnnouncer(snapshot),
        { initialProps: { snapshot: hostAt() } },
      );
      rerender({ snapshot: hostAt([host, me, sam]) });
      expect(result.current.text).toBe("Sam joined");
      act(() => {
        vi.advanceTimersByTime(4000);
      });
      rerender({ snapshot: hostAt([host, me]) });
      expect(result.current).toEqual({ text: "Sam left", seq: 2 });
      act(() => {
        vi.advanceTimersByTime(4000);
      });
      expect(result.current.text).toBe("Sam left");
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(result.current).toEqual({ text: "", seq: 2 });
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops the timer when the page unmounts", () => {
    vi.useFakeTimers();
    try {
      const { rerender, unmount } = setup(room());
      rerender({ snapshot: room([host, me, sam]), meId: "p_g" });
      expect(vi.getTimerCount()).toBe(1);
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("useRosterAnnouncer with two people of one name", () => {
  it("says which of them joined", () => {
    const view = setup(room([host, me]));
    const second = recordParticipant({
      participant_id: "p_2",
      display_name: "Ava",
      display_label: "Ava (2)",
    });
    view.rerender({ snapshot: room([host, me, second]), meId: "p_g" });
    expect(view.result.current.text).toBe("Ava (2) joined");
  });
});
