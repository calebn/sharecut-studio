import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { rememberFrozenReview } from "../frozenReview";
import { applyServerClock, resetServerClock } from "../presence/clock";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sessionRoster } from "../test/fixtures";
import { useFollowTransport } from "./useFollowTransport";

describe("useFollowTransport", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
  });

  afterEach(() => {
    vi.useRealTimers();
    resetServerClock();
    rememberFrozenReview("frozen", false);
    useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
    localStorage.clear();
  });

  it("a clock sample alone does not re-render or notify the store", () => {
    let renders = 0;
    renderHook(() => {
      renders += 1;
      useDawStore((s) => s.followingClientId);
      useFollowTransport();
    });
    const rendersBefore = renders;
    let notified = false;
    const unsub = useDawStore.subscribe(() => {
      notified = true;
    });
    try {
      applyServerClock(Date.now() * 1e6);
    } finally {
      unsub();
    }
    expect(notified).toBe(false);
    expect(renders).toBe(rendersBefore);
  });

  it("unfollows when the target leaves", () => {
    useDawStore.setState({
      followingClientId: "gone",
      sessionClients: sessionRoster([]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().followingClientId).toBeNull();
  });

  it("seeks when paused playheads drift", () => {
    useDawStore.setState({
      followingClientId: "a",
      playheadSec: 1,
      isPlaying: false,
      playStartSec: 1,
      sessionClients: sessionRoster([
        {
          client_id: "a",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: {
            transport: {
              playing: false,
              playhead_sec: 8,
              rate: 1,
              stamped_ns: Date.now() * 1e6,
            },
          },
        },
      ]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().playheadSec).toBe(8);
    expect(useDawStore.getState().playStartSec).toBeNull();
    useDawStore.getState().stopPlayback();
    expect(useDawStore.getState().playheadSec).toBe(8);
  });

  it("starts playback when the leader is already playing", () => {
    const nowNs = Date.now() * 1e6;
    useDawStore.setState({
      followingClientId: "a",
      playheadSec: 0,
      isPlaying: false,
      sessionClients: sessionRoster([
        {
          client_id: "a",
          role: "viewer",
          last_seen_ns: nowNs,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 4,
              rate: 1,
              stamped_ns: nowNs,
            },
          },
        },
      ]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().playheadSec).toBeGreaterThan(3);
  });

  it("follows the root leader when the target is also following", () => {
    const nowNs = Date.now() * 1e6;
    useDawStore.setState({
      followingClientId: "mid",
      playheadSec: 0,
      isPlaying: false,
      sessionClients: sessionRoster([
        {
          client_id: "mid",
          role: "viewer",
          last_seen_ns: nowNs,
          meta: { following: "lead" },
        },
        {
          client_id: "lead",
          role: "viewer",
          last_seen_ns: nowNs,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 6,
              rate: 1,
              stamped_ns: nowNs,
            },
          },
        },
      ]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().playheadSec).toBeGreaterThan(5);
  });
  it("corrects on a timer without React playhead renders and keeps the leader rate", () => {
    const release = bindPlaybackClock(() => useDawStore.getState().playheadSec);
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    useDawStore.setState({
      followingClientId: "leader",
      isPlaying: false,
      playbackRate: 1,
      sessionClients: sessionRoster([
        {
          client_id: "leader",
          role: "viewer",
          last_seen_ns: 1e9,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 4,
              rate: 1.5,
              stamped_ns: 1e9,
            },
          },
        },
      ]),
    });
    let renders = 0;
    const { unmount } = renderHook(() => {
      renders += 1;
      useFollowTransport();
    });
    expect(useDawStore.getState().playbackRate).toBe(1.5);
    const afterMount = renders;
    const rateChanges: number[] = [];
    const unsubscribe = useDawStore.subscribe((s, prev) => {
      if (s.playbackRate !== prev.playbackRate)
        rateChanges.push(s.playbackRate);
    });
    act(() => {
      for (let i = 1; i <= 25; i++) {
        useDawStore.getState().setPlayheadSec(4 + i * 0.015, "playback");
        vi.advanceTimersByTime(10);
      }
    });
    expect(renders).toBe(afterMount);
    expect(rateChanges).toEqual([]);
    act(() => {
      useDawStore.getState().setPlayheadSec(4.63, "playback");
      vi.advanceTimersByTime(250);
    });
    expect(useDawStore.getState().playbackRate).toBeCloseTo(1.545);
    unsubscribe();
    unmount();
    expect(vi.getTimerCount()).toBe(0);
    release();
  });

  it("does not notify on redundant rate writes and preserves same-position seek semantics", () => {
    useDawStore.getState().setPlaybackRate(1);
    const notified = vi.fn();
    const unsubscribe = useDawStore.subscribe(notified);
    useDawStore.getState().setPlaybackRate(1);
    expect(notified).not.toHaveBeenCalled();
    const before = useDawStore.getState().playheadSeekRevision;
    useDawStore.getState().beginSourcePreview({
      ownerId: "wordbar",
      media: { kind: "raw", trackId: "host", sourceId: null, cacheKey: "raw" },
      startSec: 0,
      endSec: 1,
    });
    useDawStore.getState().setPlayheadSec(useDawStore.getState().playheadSec);
    expect(useDawStore.getState().sourcePreview).toBeNull();
    expect(useDawStore.getState().playheadSeekRevision).toBe(before + 1);
    unsubscribe();
  });

  it("a follower with a chosen speed plays the leader's rate and returns to its own after unfollow", () => {
    useDawStore.getState().setPlaybackSpeed(1.5);
    const nowNs = Date.now() * 1e6;
    useDawStore.setState({
      followingClientId: "a",
      playheadSec: 0,
      isPlaying: false,
      sessionClients: sessionRoster([
        {
          client_id: "a",
          role: "viewer",
          last_seen_ns: nowNs,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 4,
              rate: 1,
              stamped_ns: nowNs,
            },
          },
        },
      ]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().playbackRate).toBe(1);
    act(() => useDawStore.getState().stopFollow());
    expect(useDawStore.getState().playbackRate).toBe(1.5);
  });

  describe("a leader's real rate on every path", () => {
    // The local clock integrates the store's playbackRate, so a follower that plays slower than the leader's rate falls behind its expected position and the hook seeks.
    const driftSeeks = (projectPath: string, rate: number) => {
      vi.useFakeTimers();
      vi.setSystemTime(1000);
      useDawStore.getState().hydrate(projectPath, minimalProject());
      let position = 4;
      const release = bindPlaybackClock(() => position);
      let seeks = 0;
      const rates: number[] = [];
      const unsubscribe = useDawStore.subscribe((st, prev) => {
        if (st.playheadSeekRevision !== prev.playheadSeekRevision) {
          seeks += 1;
          position = st.playheadSec;
        }
        if (st.playbackRate !== prev.playbackRate) rates.push(st.playbackRate);
      });
      useDawStore.setState({
        followingClientId: "lead",
        playheadSec: 0,
        isPlaying: false,
        sessionClients: sessionRoster([
          {
            client_id: "lead",
            role: "viewer",
            last_seen_ns: 1e9,
            meta: {
              transport: {
                playing: true,
                playhead_sec: 4,
                rate,
                stamped_ns: 1e9,
              },
            },
          },
        ]),
      });
      const { unmount } = renderHook(() => useFollowTransport());
      try {
        position = useDawStore.getState().playheadSec;
        seeks = 0;
        for (let i = 0; i < 200; i++) {
          act(() => {
            vi.advanceTimersByTime(50);
          });
          position += 0.05 * useDawStore.getState().playbackRate;
          // The leader keeps alive, which also refreshes last_seen_ns.
          if (i % 10 === 9) {
            const nowNs = Date.now() * 1e6;
            act(() =>
              useDawStore.getState().setSessionClients([
                {
                  client_id: "lead",
                  role: "viewer",
                  last_seen_ns: nowNs,
                  meta: {
                    transport: {
                      playing: true,
                      playhead_sec: 4 + ((nowNs - 1e9) / 1e9) * rate,
                      rate,
                      stamped_ns: nowNs,
                    },
                  },
                } as never,
              ]),
            );
          }
        }
        return { seeks, rates };
      } finally {
        unsubscribe();
        unmount();
        release();
      }
    };

    it.each([
      ["a live link", shareProjectKey("tok")],
      ["the element path", "/tmp/ep.project.json"],
    ])("never seeks over 10 s at 1.5x and 1.25x on %s", (_name, path) => {
      for (const rate of [1.5, 1.25]) {
        const { seeks, rates } = driftSeeks(path, rate);
        expect(seeks).toBe(0);
        expect(rates.every((r) => r >= rate * 0.97 - 1e-9)).toBe(true);
        useDawStore.setState({ followingClientId: null });
      }
    });

    it("plays a leader's chosen 1.5x as published on a live link (pitch shifts until slice 2)", () => {
      useDawStore.getState().hydrate(shareProjectKey("tok"), minimalProject());
      const nowNs = Date.now() * 1e6;
      useDawStore.setState({
        followingClientId: "a",
        playheadSec: 0,
        isPlaying: false,
        sessionClients: sessionRoster([
          {
            client_id: "a",
            role: "viewer",
            last_seen_ns: nowNs,
            meta: {
              transport: {
                playing: true,
                playhead_sec: 4,
                rate: 1.5,
                stamped_ns: nowNs,
              },
            },
          },
        ]),
      });
      renderHook(() => useFollowTransport());
      expect(useDawStore.getState().playbackRate).toBe(1.5);
    });
  });

  it("applies leader pause/rate edges immediately and stops correcting after unfollow", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    const leader = {
      client_id: "leader",
      role: "viewer",
      last_seen_ns: 1e9,
      meta: {
        transport: { playing: true, playhead_sec: 4, rate: 1, stamped_ns: 1e9 },
      },
    };
    useDawStore.setState({
      followingClientId: "leader",
      sessionClients: sessionRoster([leader]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    act(() =>
      useDawStore.getState().setSessionClients([
        {
          ...leader,
          meta: {
            transport: {
              ...leader.meta.transport,
              playing: false,
              playhead_sec: 5,
              rate: 1.2,
            },
          },
        },
      ]),
    );
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playheadSec).toBe(5);
    expect(useDawStore.getState().playbackRate).toBe(1.2);
    act(() => useDawStore.getState().stopFollow());
    act(() => {
      useDawStore.getState().setPlayheadSec(12);
      vi.advanceTimersByTime(1000);
    });
    expect(useDawStore.getState().playheadSec).toBe(12);
    expect(useDawStore.getState().playbackRate).toBe(1);
    unmount();
  });
  it("corrects remote seeks immediately while ordinary keepalives wait for the timer", () => {
    const release = bindPlaybackClock(() => useDawStore.getState().playheadSec);
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    const leader = {
      client_id: "lead",
      role: "viewer",
      last_seen_ns: 1e9,
      meta: {
        transport: { playing: true, playhead_sec: 4, rate: 1, stamped_ns: 1e9 },
      },
    };
    useDawStore.setState({
      followingClientId: "lead",
      isPlaying: false,
      sessionClients: sessionRoster([leader]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    const revision = useDawStore.getState().playheadSeekRevision;
    const rateWrites = vi.spyOn(useDawStore.getState(), "setPlaybackRate");
    act(() => {
      useDawStore.getState().setSessionClients([
        {
          ...leader,
          meta: {
            transport: {
              ...leader.meta.transport,
              playhead_sec: 4.2,
              stamped_ns: 1.2e9,
            },
          },
        },
      ]);
    });
    expect(useDawStore.getState().playheadSeekRevision).toBe(revision);
    expect(rateWrites).not.toHaveBeenCalled();
    act(() => {
      useDawStore.getState().setSessionClients([
        {
          ...leader,
          meta: {
            transport: {
              ...leader.meta.transport,
              playhead_sec: 20,
              stamped_ns: 1e9,
            },
          },
        },
      ]);
    });
    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revision + 1);
    act(() => {
      useDawStore.getState().setSessionClients([
        {
          ...leader,
          meta: {
            transport: {
              ...leader.meta.transport,
              playing: false,
              playhead_sec: 21,
            },
          },
        },
      ]);
    });
    act(() => {
      useDawStore.getState().setSessionClients([
        {
          ...leader,
          meta: {
            transport: {
              ...leader.meta.transport,
              playing: false,
              playhead_sec: 21.1,
            },
          },
        },
      ]);
    });
    expect(useDawStore.getState().playheadSec).toBe(21.1);
    expect(useDawStore.getState().isPlaying).toBe(false);
    unmount();
    rateWrites.mockRestore();
    release();
  });
  it("pauses local playback when starting to follow a paused leader", () => {
    useDawStore.setState({
      followingClientId: "lead",
      isPlaying: true,
      sessionClients: sessionRoster([
        {
          client_id: "lead",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: { transport: { playing: false, playhead_sec: 7, rate: 1.2 } },
        },
      ]),
    });
    renderHook(() => useFollowTransport());
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playheadSec).toBe(7);
    expect(useDawStore.getState().playbackRate).toBe(1.2);
  });
  it("corrects against live audio instead of a stale animation-frame position", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let audioPosition = 4;
    const release = bindPlaybackClock(() => audioPosition);
    useDawStore.setState({
      followingClientId: "lead",
      isPlaying: false,
      sessionClients: sessionRoster([
        {
          client_id: "lead",
          role: "viewer",
          last_seen_ns: 1e9,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 4,
              rate: 1,
              stamped_ns: 1e9,
            },
          },
        },
      ]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      audioPosition = 4.25;
      await act(() => vi.advanceTimersByTime(250));
      audioPosition = 4.4;
      act(() => {
        useDawStore.getState().setPlayheadSec(0, "playback");
        vi.advanceTimersByTime(250);
      });
      expect(useDawStore.getState().playheadSec).toBe(0);
      expect(useDawStore.getState().playbackRate).toBe(1.03);
    } finally {
      unmount();
      release();
    }
  });
  it("aligns delayed playback with rate until phase crossing, then keeps the correction policy", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let audioPosition: number | null = null;
    const release = bindPlaybackClock(() => audioPosition);
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([
        {
          client_id: "lead",
          role: "viewer",
          last_seen_ns: 1e9,
          meta: {
            transport: {
              playing: true,
              playhead_sec: 4,
              rate: 1.5,
              stamped_ns: 1e9,
            },
          },
        },
      ]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      const waitingRevision = useDawStore.getState().playheadSeekRevision;
      await act(() => vi.advanceTimersByTime(500));
      expect(useDawStore.getState().playheadSeekRevision).toBe(waitingRevision);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      audioPosition = 5.075;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playheadSeekRevision).toBe(waitingRevision);
      expect(useDawStore.getState().playbackRate).toBe(1.545);
      const alignedRevision = useDawStore.getState().playheadSeekRevision;
      audioPosition = 5.51;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playheadSeekRevision).toBe(alignedRevision);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      act(() => useDawStore.getState().stopFollow());
      audioPosition = 0;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playheadSeekRevision).toBe(alignedRevision);
    } finally {
      unmount();
      release();
    }
  });
  it("expires startup alignment on its derived deadline and clears waiting on pause/resume", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let ready = true;
    const release = bindPlaybackClock(() =>
      ready ? 4 + (Date.now() - 1000) / 1000 - 0.05 : null,
    );
    const peer = (playing: boolean, playhead_sec = 4) => ({
      client_id: "lead",
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: { transport: { playing, playhead_sec, rate: 1, stamped_ns: 1e9 } },
    });
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([peer(true)]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(1.03);
      const revision = useDawStore.getState().playheadSeekRevision;
      await act(() => vi.advanceTimersByTime(2250));
      expect(useDawStore.getState().playbackRate).toBe(1);
      expect(useDawStore.getState().playheadSeekRevision).toBe(revision);
      ready = false;
      act(() => useDawStore.getState().setSessionClients([peer(false, 8)]));
      expect(useDawStore.getState().isPlaying).toBe(false);
      act(() => useDawStore.getState().setSessionClients([peer(true)]));
      const resumedRevision = useDawStore.getState().playheadSeekRevision;
      await act(() => vi.advanceTimersByTime(500));
      expect(useDawStore.getState().playheadSeekRevision).toBe(resumedRevision);
      expect(useDawStore.getState().playbackRate).toBe(1);
      ready = true;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(1.03);
      act(() =>
        useDawStore
          .getState()
          .hydrate("/tmp/new-project.json", minimalProject()),
      );
      const switchedRevision = useDawStore.getState().playheadSeekRevision;
      await act(() => vi.advanceTimersByTime(1000));
      expect(useDawStore.getState().followingClientId).toBeNull();
      expect(useDawStore.getState().playheadSeekRevision).toBe(
        switchedRevision,
      );
    } finally {
      unmount();
      release();
    }
  });
  it("supersedes startup alignment on leader seek, rate, and target changes", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let audioPosition = 4.2;
    const release = bindPlaybackClock(() => audioPosition);
    const peer = (id: string, position: number, rate = 1) => ({
      client_id: id,
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: {
        transport: {
          playing: true,
          playhead_sec: position,
          rate,
          stamped_ns: Date.now() * 1e6,
        },
      },
    });
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([peer("lead", 4)]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(1.03);
      act(() => useDawStore.getState().setSessionClients([peer("lead", 12)]));
      expect(useDawStore.getState().playheadSec).toBe(12);
      expect(useDawStore.getState().playbackRate).toBe(1);
      audioPosition = 12.2;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(1.03);
      act(() =>
        useDawStore.getState().setSessionClients([peer("lead", 12.25, 1.5)]),
      );
      expect(useDawStore.getState().playbackRate).toBe(1.545);
      audioPosition = 12.64;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      act(() => {
        useDawStore.getState().setSessionClients([peer("other", 20)]);
        useDawStore.getState().startFollow("other");
      });
      expect(useDawStore.getState().playheadSec).toBe(20);
      expect(useDawStore.getState().playbackRate).toBe(1);
    } finally {
      unmount();
      release();
    }
  });

  it("tracks a reversing leader with signed aligning and steady drift nudges", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let audioPosition = 10.1;
    const release = bindPlaybackClock(() => audioPosition);
    const peer = (position: number, rate: number) => ({
      client_id: "lead",
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: {
        transport: {
          playing: true,
          playhead_sec: position,
          rate,
          stamped_ns: Date.now() * 1e6,
        },
      },
    });
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([peer(10, -2)]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      expect(useDawStore.getState().playbackRate).toBe(-2);
      // After 250ms at -2x, expected is 9.5; localPosition 9.6 is behind in reverse -> -2.06x.
      audioPosition = 9.6;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBeCloseTo(-2.06, 9);
      // Crossing expected finishes startup alignment back to -2x.
      audioPosition = 8.95;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBe(-2);
      // Steady lag behind in reverse speeds up magnitude (-2.06x); ahead slows (-1.94x).
      audioPosition = 8.6;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBeCloseTo(-2.06, 9);
      audioPosition = 7.9;
      await act(() => vi.advanceTimersByTime(250));
      expect(useDawStore.getState().playbackRate).toBeCloseTo(-1.94, 9);
    } finally {
      unmount();
      release();
    }
  });

  it("holds a frozen-review follower paused at its chosen rate when a live peer reverses, and resumes forward play", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    rememberFrozenReview("frozen", true);
    useDawStore.getState().hydrate(shareProjectKey("frozen"), minimalProject());
    useDawStore.getState().setPlaybackSpeed(1.5);
    const peer = (position: number, rate: number, playing = true) => ({
      client_id: "lead",
      role: "editor",
      last_seen_ns: Date.now() * 1e6,
      meta: {
        transport: {
          playing,
          playhead_sec: position,
          rate,
          stamped_ns: Date.now() * 1e6,
        },
      },
    });
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([peer(10, 1.5, true)]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      expect(useDawStore.getState().isPlaying).toBe(true);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      act(() =>
        useDawStore.getState().setSessionClients([peer(10.5, -2, true)]),
      );
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      expect(useDawStore.getState().playheadSec).toBe(10.5);
      await act(() => vi.advanceTimersByTime(500));
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(useDawStore.getState().playheadSec).toBeCloseTo(9.5, 5);
      act(() =>
        useDawStore.getState().setSessionClients([peer(9.5, 1.5, true)]),
      );
      expect(useDawStore.getState().isPlaying).toBe(true);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
    } finally {
      unmount();
    }
  });

  it("updates playbackRate immediately on a direction flip even before the audio clock settles or when startup seeks", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    let clockSec: number | null = null;
    const release = bindPlaybackClock(() => clockSec);
    const peer = (position: number, rate: number) => ({
      client_id: "lead",
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: {
        transport: {
          playing: true,
          playhead_sec: position,
          rate,
          stamped_ns: Date.now() * 1e6,
        },
      },
    });
    useDawStore.setState({
      followingClientId: "lead",
      sessionClients: sessionRoster([peer(10, 2)]),
    });
    const { unmount } = renderHook(() => useFollowTransport());
    try {
      expect(useDawStore.getState().playbackRate).toBe(2);
      // Rate flip with localPosition === null updates rate without a 250ms lag.
      act(() => useDawStore.getState().setSessionClients([peer(10, -1)]));
      expect(useDawStore.getState().playbackRate).toBe(-1);
      // Rate flip where startup seek fires (>250ms drift) also applies the new signed rate immediately.
      clockSec = 8;
      act(() => useDawStore.getState().setSessionClients([peer(10, -4)]));
      expect(useDawStore.getState().playbackRate).toBe(-4);
    } finally {
      unmount();
      release();
    }
  });
});
