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
    expect(state.ownedLeftByParticipant.size).toBe(0);
  });

  it("clears on a two-step fresh-tab rejoin (Guest placeholder then UpdateName) without letting a stranger placeholder clear Guest declined", () => {
    // Earlier unnamed guest declined, and Jon left.
    const unnamed = recordParticipant({
      participant_id: "p_g1",
      role: "guest",
      display_name: "Guest",
      consented: false,
    });
    let state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, unnamed, jon({ connected: false })]),
    );
    expect(state.active.map((n) => n.text)).toEqual([
      "Guest declined",
      "Jon left",
    ]);
    expect([...state.ownedLeftByParticipant.values()]).toEqual(["Jon left"]);

    // Step 1: Jon opens a fresh browser tab and connects with placeholder "Guest".
    const freshTab = recordParticipant({
      participant_id: "p_fresh",
      role: "guest",
      display_name: "Guest",
      consented: null,
    });
    state = reconcileGoneGuests(
      state,
      snap([host, unnamed, jon({ connected: false }), freshTab]),
    );
    // Must NOT clear "Guest declined" (placeholder stranger) nor "Jon left" yet.
    expect(state.active.map((n) => n.text)).toEqual([
      "Guest declined",
      "Jon left",
    ]);

    // Step 2: freshTab sends UpdateName("Jon").
    state = reconcileGoneGuests(
      state,
      snap([
        host,
        unnamed,
        jon({ connected: false }),
        { ...freshTab, display_name: "Jon" },
      ]),
    );
    expect(state.active.map((n) => n.text)).toEqual(["Guest declined"]);
    // Clearing p_jon also releases ownedLeftByParticipant so a later drop by p_fresh announces.
    expect(state.ownedLeftByParticipant.size).toBe(0);
  });

  it("tolerates partial snapshots without a participants array", () => {
    const partial = {
      session_id: "room1",
      state: "lobby",
      take_index: -1,
    } as unknown as RecordSnapshot;
    const state = reconcileGoneGuests(EMPTY_GONE_GUESTS, partial);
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
  it("drops owned left lines while preserving joins, other leaves, and names containing periods", () => {
    const owned = new Set([
      "Anneke left",
      "Dr. Jon left",
      "Sarah J. Parker left",
    ]);
    expect(filterRosterAnnouncement("Anneke left", owned)).toBe("");
    expect(filterRosterAnnouncement("Anneke left. Pat left", owned)).toBe(
      "Pat left",
    );
    expect(filterRosterAnnouncement("Dr. Jon left", owned)).toBe("");
    expect(
      filterRosterAnnouncement("Sarah J. Parker left. Pat left", owned),
    ).toBe("Pat left");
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

  it("prunes focus/hover state on dismiss so a later departure of the same guest still auto-clears", () => {
    const first = snap([host, jon({ consented: false })], {
      server_time_ns: 1,
    });
    act(() => useRecordHostStore.getState().setSnapshot(first));
    const people = roomPeople(first, { youId: HOST_PARTICIPANT_ID });

    const { result, rerender } = renderHook(
      ({ p }: { p: ReturnType<typeof roomPeople> }) =>
        useGoneGuestNotices(p, WAITING),
      { initialProps: { p: people } },
    );
    act(() => result.current.setFocused("p_jon:declined", true));
    // Dismiss while focused (no onBlur fires on detached button).
    act(() => result.current.dismiss("p_jon:declined"));
    expect(result.current.notices).toEqual([]);

    // Same guest rejoins, then declines a second time.
    const rejoined = snap([host, jon({ consented: true })], {
      server_time_ns: 2,
    });
    act(() => useRecordHostStore.getState().setSnapshot(rejoined));
    rerender({ p: roomPeople(rejoined, { youId: HOST_PARTICIPANT_ID }) });

    const again = snap([host, jon({ consented: false })], {
      server_time_ns: 3,
    });
    act(() => useRecordHostStore.getState().setSnapshot(again));
    rerender({ p: roomPeople(again, { youId: HOST_PARTICIPANT_ID }) });
    expect(result.current.notices.map((n) => n.text)).toEqual(["Jon declined"]);

    act(() => {
      vi.advanceTimersByTime(GONE_GUEST_SEEN_MS);
    });
    expect(result.current.notices).toEqual([]);
  });

  it("does not churn timers when people or phase objects are recreated on each render", () => {
    const first = snap([host, jon({ consented: false })], {
      server_time_ns: 1,
    });
    act(() => useRecordHostStore.getState().setSnapshot(first));
    const setTimeoutSpy = vi.spyOn(globalThis, "setTimeout");

    const { rerender } = renderHook(
      ({ tick }: { tick: number }) =>
        useGoneGuestNotices(
          roomPeople(first, { youId: HOST_PARTICIPANT_ID, youLevel: tick }),
          { kind: "waiting" },
        ),
      { initialProps: { tick: 0 } },
    );
    const initialCalls = setTimeoutSpy.mock.calls.length;
    for (let tick = 1; tick <= 5; tick += 1) {
      rerender({ tick });
    }
    expect(setTimeoutSpy.mock.calls.length).toBe(initialCalls);
  });
});

describe("reconcileGoneGuests with two people of one name", () => {
  it("says which of them left", () => {
    const second = jon({
      participant_id: "p_jon2",
      display_label: "Jon (2)",
      connected: false,
    });
    const state = reconcileGoneGuests(
      EMPTY_GONE_GUESTS,
      snap([host, jon({ participant_id: "p_jon" }), second]),
    );
    expect(state.active.map((item) => item.text)).toEqual(["Jon (2) left"]);
  });
});
