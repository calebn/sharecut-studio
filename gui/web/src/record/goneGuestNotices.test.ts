import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RoomPhase } from "../system/roomPhase";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import {
  dismissGoneGuestKey,
  EMPTY_GONE_GUESTS,
  filterRosterAnnouncement,
  GONE_GUEST_SEEN_MS,
  reconcileGoneGuests,
} from "./goneGuestNotices";
import { useRecordHostStore } from "./hostStore";
import { HOST_PARTICIPANT_ID, roomPeople } from "./roomPeople";
import type { RecordParticipant, RecordSnapshot } from "./types";
import { useGoneGuestNotices } from "./useGoneGuestNotices";

const host = recordParticipant({
  participant_id: HOST_PARTICIPANT_ID,
  role: "host",
  display_name: "Maya",
});

const jon = (over: Partial<RecordParticipant> = {}) =>
  recordParticipant({
    participant_id: "p_jon",
    role: "guest",
    display_name: "Jon",
    ...over,
  });

const anneke = (over: Partial<RecordParticipant> = {}) =>
  recordParticipant({
    participant_id: "p_anneke",
    role: "guest",
    display_name: "Anneke",
    ...over,
  });

const pat = (over: Partial<RecordParticipant> = {}) =>
  recordParticipant({
    participant_id: "p_pat",
    role: "producer",
    display_name: "Pat",
    ...over,
  });

const snap = (
  participants: RecordParticipant[],
  over: Partial<RecordSnapshot> = {},
) =>
  recordSnapshot({
    session_id: "room1",
    state: "lobby",
    take_index: -1,
    participants,
    ...over,
  });

describe("reconcileGoneGuests", () => {
  it("reports a guest who declined or left before a take, and never the host or a producer", () => {
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([
        { ...host, consented: false, connected: false },
        jon({ consented: false }),
        anneke({ connected: false }),
        pat({ connected: false }),
      ]),
    );
    expect(state.active.map((n) => n.text)).toEqual([
      "Jon declined",
      "Anneke left",
    ]);
    expect([...state.ownedLeftByParticipant.values()]).toEqual(["Anneke left"]);

    // Mid-take: left guest keeps their tile (no notice), declined guest still frees theirs.
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ consented: false }), anneke({ connected: false })], {
        state: "recording",
        take_index: 0,
      }),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Jon declined"]);
    // Owned left stays recorded until Anneke rejoins so srNotes will not re-speak it on take start.
    expect([...state.ownedLeftByParticipant.values()]).toEqual(["Anneke left"]);
  });

  it("clears when dismissed, stays cleared across snapshots, and shows again after a rejoin and second departure", () => {
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, jon({ consented: null })]),
    );
    expect(state.active).toEqual([]);

    state = reconcileGoneGuests(state, snap([host, jon({ consented: false })]));
    expect(state.active.map((n) => n.text)).toEqual(["Jon declined"]);

    state = dismissGoneGuestKey(state, "p_jon:declined");
    expect(state.active).toEqual([]);

    // Staying declined or disconnecting after declining does not re-trigger the notice.
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ consented: false, connected: false })]),
    );
    expect(state.active).toEqual([]);

    // Jon rejoins, then later leaves before the take: fresh notice appears.
    state = reconcileGoneGuests(state, snap([host, jon({ consented: true })]));
    expect(state.active).toEqual([]);
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ consented: true, connected: false })]),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Jon left"]);
  });

  it("clears immediately when the same participant_id rejoins or is removed", () => {
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, jon({ consented: false }), anneke({ connected: false })]),
    );
    expect(state.active.map((n) => n.text)).toEqual([
      "Jon declined",
      "Anneke left",
    ]);

    state = reconcileGoneGuests(
      state,
      snap([host, jon({ consented: true }), anneke({ removed: true })]),
    );
    expect(state.active).toEqual([]);
    expect(state.ownedLeftByParticipant.size).toBe(0);
  });

  it("clears when the same person rejoins from a fresh tab with a new id, without clearing for an already-active namesake", () => {
    const jon2 = recordParticipant({
      participant_id: "p_jon_2",
      role: "guest",
      display_name: "Jon",
    });

    // Two Jons already active: p_jon leaves, p_jon_2 was already active so notice stays.
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, jon(), jon2]),
    );
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ connected: false }), jon2]),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Jon left"]);

    // A brand-new tab for Jon joins (p_jon_3): clears p_jon's notice and remembers it cleared.
    const jon3 = recordParticipant({
      participant_id: "p_jon_3",
      role: "guest",
      display_name: " jon ",
      consented: null,
    });
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ connected: false }), jon2, jon3]),
    );
    expect(state.active).toEqual([]);
    // Subsequent snapshot keeps old p_jon suppressed.
    state = reconcileGoneGuests(
      state,
      snap([
        host,
        jon({ connected: false }),
        jon2,
        { ...jon3, consented: true },
      ]),
    );
    expect(state.active).toEqual([]);
  });

  it("resets on null snapshot or room change and falls back to Guest on blank names", () => {
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, jon({ display_name: "   ", consented: false })]),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Guest declined"]);
    state = dismissGoneGuestKey(state, "p_jon:declined");
    expect(state.active).toEqual([]);

    // Different room resets dismissed keys.
    state = reconcileGoneGuests(
      state,
      snap([host, jon({ consented: false })], { session_id: "room2" }),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Jon declined"]);

    expect(reconcileGoneGuests(state, null)).toEqual(EMPTY_GONE_GUESTS);
  });
});

describe("filterRosterAnnouncement", () => {
  it("drops owned left lines while preserving joins and other people's leaves", () => {
    const owned = new Set(["Anneke left"]);
    expect(filterRosterAnnouncement("Anneke left", owned)).toBe("");
    expect(filterRosterAnnouncement("Anneke left. Pat left", owned)).toBe(
      "Pat left",
    );
    expect(filterRosterAnnouncement("Sam joined", owned)).toBe("Sam joined");
  });
});

describe("useGoneGuestNotices", () => {
  const WAITING: RoomPhase = { kind: "waiting" };
  let visibility: DocumentVisibilityState = "visible";

  beforeEach(() => {
    vi.useFakeTimers();
    visibility = "visible";
    vi.spyOn(document, "visibilityState", "get").mockImplementation(
      () => visibility,
    );
    useRecordHostStore.getState().setSnapshot(null);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    useRecordHostStore.getState().setSnapshot(null);
  });

  const setVisibility = (next: DocumentVisibilityState) => {
    visibility = next;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
  };

  it("auto-clears after GONE_GUEST_SEEN_MS while visible, pausing while hidden, hovered, or focused", () => {
    const first = snap([host, jon({ consented: false })], {
      server_time_ns: 1,
    });
    act(() => useRecordHostStore.getState().setSnapshot(first));
    const people = roomPeople(first, { youId: HOST_PARTICIPANT_ID });

    const { result } = renderHook(() => useGoneGuestNotices(people, WAITING));
    expect(result.current.notices.map((n) => n.text)).toEqual(["Jon declined"]);

    // 3s elapsed, then tab becomes hidden for 20s: must not clear while hidden.
    act(() => {
      vi.advanceTimersByTime(3_000);
    });
    setVisibility("hidden");
    act(() => {
      vi.advanceTimersByTime(20_000);
    });
    expect(result.current.notices).toHaveLength(1);

    // Back visible, then hovered for 20s: must not clear while hovered.
    setVisibility("visible");
    act(() => result.current.setHovered("p_jon:declined", true));
    act(() => {
      vi.advanceTimersByTime(20_000);
    });
    expect(result.current.notices).toHaveLength(1);

    // Focus enters before mouse leaves: still paused while focused.
    act(() => result.current.setFocused("p_jon:declined", true));
    act(() => result.current.setHovered("p_jon:declined", false));
    act(() => {
      vi.advanceTimersByTime(20_000);
    });
    expect(result.current.notices).toHaveLength(1);

    // Blur resumes remaining ~5s dwell.
    act(() => result.current.setFocused("p_jon:declined", false));
    act(() => {
      vi.advanceTimersByTime(GONE_GUEST_SEEN_MS - 3_100);
    });
    expect(result.current.notices).toHaveLength(1);
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(result.current.notices).toEqual([]);
  });

  it("does not lose pending notices when RecordStage unmounts before dwell expires", () => {
    const first = snap([host, jon({ consented: false })], {
      server_time_ns: 1,
    });
    act(() => useRecordHostStore.getState().setSnapshot(first));
    const people = roomPeople(first, { youId: HOST_PARTICIPANT_ID });

    const mounted = renderHook(() => useGoneGuestNotices(people, WAITING));
    act(() => {
      vi.advanceTimersByTime(2_000);
    });
    mounted.unmount();

    // Time passes while the host is on another stage.
    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(useRecordHostStore.getState().goneGuests.active).toHaveLength(1);

    const remounted = renderHook(() => useGoneGuestNotices(people, WAITING));
    expect(remounted.result.current.notices.map((n) => n.text)).toEqual([
      "Jon declined",
    ]);
  });
});
