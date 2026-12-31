import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { useFollowUi } from "../hooks/useFollowUi";
import { useDawStore } from "../state/dawStore";
import { last } from "../test/at";
import { minimalProject, sessionRoster } from "../test/fixtures";
import { setPresenceCursor, setPresenceCursorSink } from "./followSync";
import { presenceRate, usePresencePublisher } from "./usePresencePublisher";

function lastUi(sent: Record<string, unknown>[]): Record<string, unknown> {
  const frames = sent.filter((f) => (f.meta as { ui?: unknown }).ui != null);
  expect(frames.length).toBeGreaterThan(0);
  return (last(frames).meta as { ui: Record<string, unknown> }).ui;
}

describe("usePresencePublisher", () => {
  beforeEach(() => {
    useDawStore.setState(useDawStore.getInitialState(), true);
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
  });
  afterEach(() => {
    setPresenceCursorSink(null);
    vi.useRealTimers();
    useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
    localStorage.clear();
  });

  it("omits copied playhead and viewport while following", () => {
    useDawStore.setState({
      followingClientId: "host",
      playheadSec: 12,
      isPlaying: true,
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() =>
      usePresencePublisher((frame) => sent.push(frame), "Guest"),
    );
    expect(sent.length).toBeGreaterThan(0);
    expect(
      sent.some((f) => (f.meta as { following?: string }).following === "host"),
    ).toBe(true);
    for (const frame of sent) {
      expect(frame).not.toHaveProperty("playhead_sec");
      const meta = frame.meta as {
        transport?: { playhead_sec?: number } | null;
        viewport?: unknown;
      };
      expect(
        meta.transport == null || meta.transport.playhead_sec == null,
      ).toBe(true);
      expect(meta.viewport == null).toBe(true);
    }
  });

  it("uses the committed label without resetting publication or client sequence", () => {
    useDawStore.setState({ followingClientId: null, isPlaying: false });
    const sent: Record<string, unknown>[] = [];
    const send = (frame: Record<string, unknown>) => sent.push(frame);
    const { rerender } = renderHook(
      ({ label }) => usePresencePublisher(send, label),
      { initialProps: { label: "Before" } },
    );
    const before = sent.length;
    const sequence = sent.at(-1)?.client_seq as number;
    rerender({ label: "After" });
    expect(sent).toHaveLength(before);
    act(() => useDawStore.setState({ isPlaying: true }));
    expect(sent).toHaveLength(before + 1);
    expect(sent.at(-1)).toMatchObject({
      label: "After",
      client_seq: sequence + 1,
      meta: { display_name: "After" },
    });
  });

  it("publishes a padded fixed-playhead viewport from 0 (#385)", () => {
    // Scrolled 15 s before the start; no measured viewport, so a 60 s span.
    useDawStore.setState({
      followingClientId: null,
      scrollLeft: -150,
      zoomPxPerSec: 10,
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() =>
      usePresencePublisher((frame) => sent.push(frame), "Guest"),
    );
    const viewports = sent
      .map((f) => (f.meta as { viewport?: unknown }).viewport)
      .filter(Boolean) as { start_sec: number; end_sec: number }[];
    expect(viewports.length).toBeGreaterThan(0);
    // Shifted to 0, not shrunk: followers keep the same zoom.
    expect(viewports.at(-1)).toEqual({ start_sec: 0, end_sec: 60 });
  });

  it("still publishes ui while following, a guest's Comments whatever the stored section", () => {
    useDawStore.setState({
      followingClientId: "host",
      guestMode: "comment",
      stage: "review",
      reviewSection: "queue",
      auditionMode: "fx",
      viewerMute: { host: true, guest: false },
      soloTracks: { guest: true },
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() =>
      usePresencePublisher((frame) => sent.push(frame), "Guest"),
    );
    const withUi = sent.find((f) => {
      const meta = f.meta as { ui?: { tab?: string; viewer_mute?: string[] } };
      return meta.ui != null;
    });
    expect(withUi).toBeTruthy();
    const ui = (withUi!.meta as { ui: Record<string, unknown> }).ui;
    expect(ui.tab).toBe("comments");
    expect(ui.audition).toBe("fx");
    expect(ui.viewer_mute).toEqual(["host"]);
    expect(ui.solo).toEqual(["guest"]);
    for (const frame of sent) {
      const meta = frame.meta as { transport?: unknown };
      expect(meta.transport == null).toBe(true);
    }
  });

  it("does not let a disconnected publisher steal the cursor sink", () => {
    const hostSent: Record<string, unknown>[] = [];
    renderHook(() => {
      usePresencePublisher((frame) => hostSent.push(frame), "Host");
      usePresencePublisher(null, "Guest");
    });
    const before = hostSent.length;
    setPresenceCursor({ anchor: "track:guest:mute", x: 0.5, y: 0.5 });
    const added = hostSent.slice(before);
    expect(
      added.some((f) => {
        const meta = f.meta as { cursor?: { anchor?: string } };
        return meta.cursor?.anchor === "track:guest:mute";
      }),
    ).toBe(true);
  });

  it("publishes the person's own listening while an assistant plays a track", () => {
    const mine = { auditionMode: "mix", editedAudition: "mix" } as const;
    const during = {
      auditionMode: "fx",
      editedAudition: "fx",
      viewerMute: {},
      soloTracks: { guest: true },
    } as const;
    useDawStore.setState({
      ...during,
      agentAudition: {
        before: { ...mine, viewerMute: { host: true }, soloTracks: {} },
        during,
        untilSec: 8,
      },
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() => usePresencePublisher((frame) => sent.push(frame), "Host"));
    expect(lastUi(sent)).toMatchObject({
      audition: "mix",
      viewer_mute: ["host"],
      solo: [],
    });
  });

  it("maps a touch desktop stage to a phone mode that followers apply", () => {
    useDawStore.setState({
      followingClientId: null,
      pointerKind: "coarse",
      stage: "edit",
      editSurface: "text",
      shellBreakpoint: "desktop",
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() =>
      usePresencePublisher((frame) => sent.push(frame), "Guest"),
    );
    const ui = lastUi(sent);
    expect(ui.tab).toBe("transcript");
    expect(ui.mobile_mode).toBe("text");

    useDawStore.setState({
      shellBreakpoint: "phone",
      followingClientId: "leader",
      stage: "review",
      editSurface: "lanes",
      sessionClients: sessionRoster([
        {
          client_id: "leader",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: { ui },
        },
      ]),
    });
    renderHook(() => useFollowUi());
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().editSurface).toBe("text");
  });

  it.each([
    ["review", "listen"],
    ["edit", "timeline"],
    ["prepare", "more"],
  ] as const)(
    "publishes the %s stage as phone mode %s for a mouse leader",
    (stage, mode) => {
      useDawStore.setState({
        followingClientId: null,
        pointerKind: "fine",
        stage,
        editSurface: "lanes",
        shellBreakpoint: "phone",
      });
      const sent: Record<string, unknown>[] = [];
      renderHook(() =>
        usePresencePublisher((frame) => sent.push(frame), "Guest"),
      );
      expect(lastUi(sent).mobile_mode).toBe(mode);
    },
  );

  it("sends no phone mode from a mouse desktop", () => {
    useDawStore.setState({
      followingClientId: null,
      pointerKind: "fine",
      stage: "edit",
      shellBreakpoint: "desktop",
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() =>
      usePresencePublisher((frame) => sent.push(frame), "Guest"),
    );
    expect(lastUi(sent).mobile_mode).toBeNull();
  });

  it("publishes store changes without re-rendering its host", async () => {
    useDawStore.setState({
      followingClientId: null,
      isPlaying: false,
      playheadSec: 0,
      selection: null,
      stage: "edit",
    });
    const sent: Record<string, unknown>[] = [];
    let renders = 0;
    renderHook(() => {
      renders += 1;
      usePresencePublisher((frame) => sent.push(frame), "Host");
    });
    const rendersAfterMount = renders;
    act(() => {
      useDawStore.setState({ isPlaying: true, playheadSec: 4 });
      useDawStore.setState({ playheadSec: 5 });
      useDawStore.setState({ scrollLeft: 120 });
      useDawStore.setState({ stage: "review" });
    });
    expect(renders).toBe(rendersAfterMount);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 1100));
    });
    const metas = sent.map((f) => f.meta as Record<string, unknown>);
    expect(
      metas.some(
        (m) =>
          (m.transport as { playing?: boolean } | undefined)?.playing === true,
      ),
    ).toBe(true);
    expect(
      metas.some(
        (m) => (m.ui as { tab?: string } | undefined)?.tab === "impact",
      ),
    ).toBe(true);
    const last = metas.findLast((m) => m.transport != null) as {
      transport: { playhead_sec: number };
    };
    expect(last.transport.playhead_sec).toBe(5);
  });

  it("publishes the rate it actually plays at, so a follower stays in sync with a chosen speed", async () => {
    useDawStore.getState().setPlaybackSpeed(1.5);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: false,
      playheadSec: 3,
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() => usePresencePublisher((frame) => sent.push(frame), "Host"));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 250));
    });
    const rates = sent
      .map((f) => (f.meta as { transport?: { rate: number } }).transport)
      .flatMap((t) => (t ? [t.rate] : []));
    expect(rates.at(-1)).toBe(1.5);
  });

  it("publishes a playback rate change while paused", async () => {
    useDawStore.setState({
      followingClientId: null,
      isPlaying: false,
      playheadSec: 3,
      playbackRate: 1,
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() => usePresencePublisher((frame) => sent.push(frame), "Host"));
    act(() => {
      useDawStore.setState({ playbackRate: 1.5 });
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 250));
    });
    const last = sent
      .map((f) => f.meta as Record<string, unknown>)
      .findLast((m) => m.transport != null) as { transport: { rate: number } };
    expect(last.transport.rate).toBe(1.5);
  });
  it("publishes one fresh transport per second, urgent seek/rate edges, and no follower feedback", () => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 0,
      playbackRate: 1,
    });
    const sent: Record<string, unknown>[] = [];
    const send = (f: Record<string, unknown>) => sent.push(f);
    const { unmount } = renderHook(() => usePresencePublisher(send, "Host"));
    const transports = () =>
      sent.flatMap((f) => {
        const meta = f.meta as {
          transport?: { playhead_sec: number; rate: number } | null;
        };
        return meta.transport ? [meta.transport] : [];
      });
    sent.length = 0;
    act(() => {
      for (let i = 1; i <= 100; i++) {
        useDawStore.getState().setPlayheadSec(i / 50, "playback");
        vi.advanceTimersByTime(20);
      }
    });
    expect(transports()).toHaveLength(2);
    expect(transports().at(-1)?.playhead_sec).toBe(2);
    act(() => useDawStore.getState().setPlayheadSec(20));
    expect(transports().at(-1)?.playhead_sec).toBe(20);
    expect(transports()).toHaveLength(3);
    act(() => useDawStore.getState().setPlaybackRate(1.5));
    expect(transports().at(-1)?.rate).toBe(1.5);
    expect(transports()).toHaveLength(4);
    // Follow only starts for a person the server's roster lists.
    useDawStore.setState({
      sessionClients: sessionRoster([
        {
          client_id: "leader",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: {},
        },
      ]),
    });
    act(() => useDawStore.getState().startFollow("leader"));
    expect(useDawStore.getState().followingClientId).toBe("leader");
    sent.length = 0;
    act(() => {
      useDawStore.getState().setPlayheadSec(30);
      useDawStore.getState().setPlaybackRate(1.545);
      vi.advanceTimersByTime(11_000);
    });
    expect(transports()).toEqual([]);
    expect(sent.every((f) => !Object.hasOwn(f, "playhead_sec"))).toBe(true);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("publishes paused seeks, audition jumps, agent seeks, and Stop immediately", () => {
    vi.useFakeTimers();
    useDawStore.setState({
      followingClientId: null,
      isPlaying: false,
      playheadSec: 0,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    const last = () =>
      sent.findLast(
        (f) => (f.meta as { transport?: unknown }).transport != null,
      )?.meta;
    act(() => useDawStore.getState().setPlayheadSec(5));
    expect(last()).toMatchObject({
      transport: { playing: false, playhead_sec: 5 },
    });
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 20 }),
    );
    expect(last()).toMatchObject({
      transport: { playing: true, playhead_sec: 10 },
    });
    act(() => useDawStore.getState().stopPlayback());
    expect(last()).toMatchObject({
      transport: { playing: false, playhead_sec: 10 },
    });
    act(() =>
      useDawStore.getState().applyAgentSession({
        source: null,
        track_id: null,
        match_index: null,
        selection: null,
        viewer_mute: {},
        solo_tracks: {},
        tier: null,
        dry_run: false,
        server_seq: 1,
        version: 1,
        origin: "agent",
        updated_at_ns: 0,
        last_command_id: "agent-seek",
        last_role: "agent",
        audition_mode: "mix",
        playhead_sec: 15,
        is_playing: false,
        region: null,
        query: null,
      }),
    );
    expect(last()).toMatchObject({
      transport: { playing: false, playhead_sec: 15 },
    });
    unmount();
  });
  it("stamps live timeline audio rather than a stale store position", () => {
    const release = bindPlaybackClock(() => 12.25);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 12,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    try {
      const transport = sent.find(
        (f) => (f.meta as { transport?: unknown }).transport != null,
      );
      expect(transport).toMatchObject({
        playhead_sec: 12.25,
        meta: { transport: { playhead_sec: 12.25 } },
      });
      act(() => useDawStore.getState().setPlayheadSec(20));
      expect(sent.at(-1)).toMatchObject({
        playhead_sec: 20,
        meta: { transport: { playhead_sec: 20 } },
      });
    } finally {
      unmount();
      release();
    }
  });

  it("clamps the published rate magnitude to 0.5..4 in either direction and refuses zero or non-finite", () => {
    expect(presenceRate(5)).toBe(4);
    expect(presenceRate(0.25)).toBe(0.5);
    expect(presenceRate(1.5)).toBe(1.5);
    expect(presenceRate(-1)).toBe(-1);
    expect(presenceRate(-2)).toBe(-2);
    expect(presenceRate(-5)).toBe(-4);
    expect(presenceRate(-0.25)).toBe(-0.5);
    expect(presenceRate(0)).toBeNull();
    expect(presenceRate(Number.NaN)).toBeNull();
  });

  it("publishes reverse playback state when the rate is negative", () => {
    const release = bindPlaybackClock(() => 7.5);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 7,
      playbackRate: -2,
      chosenPlaybackRate: 1.5,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    try {
      const transports = sent.flatMap((f) => {
        const t = (f.meta as { transport?: unknown }).transport;
        return t ? [t as Record<string, unknown>] : [];
      });
      expect(transports.length).toBeGreaterThan(0);
      for (const t of transports)
        expect(t).toEqual({ playing: true, playhead_sec: 7.5, rate: -2 });
    } finally {
      unmount();
      release();
    }
  });

  it("publishes a hold at the live position while the rate is 0", () => {
    const release = bindPlaybackClock(() => 7.5);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 7,
      playbackRate: 0,
      chosenPlaybackRate: 2,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    try {
      const transports = sent.flatMap((f) => {
        const t = (f.meta as { transport?: unknown }).transport;
        return t ? [t as Record<string, unknown>] : [];
      });
      expect(transports.length).toBeGreaterThan(0);
      for (const t of transports)
        expect(t).toEqual({ playing: false, playhead_sec: 7.5, rate: 2 });
    } finally {
      unmount();
      release();
    }
  });

  it("publishes the playing state again when an unusable rate snaps back", () => {
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 4,
      playbackRate: 0,
      chosenPlaybackRate: 1,
    });
    const sent: Record<string, unknown>[] = [];
    renderHook(() => usePresencePublisher((f) => sent.push(f), "Host"));
    act(() => useDawStore.setState({ playbackRate: 1 }));
    const meta = last(sent).meta as { transport: unknown };
    expect(meta.transport).toMatchObject({ playing: true, rate: 1 });
  });

  it("publishes editing region for host selection and clears on idle, blur, or guest mode", () => {
    vi.useFakeTimers();
    const sent: Record<string, unknown>[] = [];
    renderHook(() => usePresencePublisher((f) => sent.push(f), "Host"));

    act(() =>
      useDawStore.setState({
        guestMode: null,
        selection: {
          kind: "range",
          target: {
            kind: "exact_range",
            intervals: [{ start: 2, end: 6 }],
            track_ids: ["host"],
            clips: [],
            media_seals: {},
          },
        },
      }),
    );
    const active = sent.at(-1)?.meta as {
      editing?: { start_sec: number; end_sec: number; label?: string } | null;
    };
    expect(active.editing).toEqual({
      start_sec: 2,
      end_sec: 6,
      track_id: "host",
      label: "Being edited",
    });

    // Blur immediately clears editing
    act(() => {
      window.dispatchEvent(new Event("blur"));
    });
    expect(
      (sent.at(-1)?.meta as { editing?: unknown } | undefined)?.editing,
    ).toBeNull();

    // Selecting again publishes, then clears after idle timeout
    act(() =>
      useDawStore.setState({
        selection: {
          kind: "range",
          target: {
            kind: "exact_range",
            intervals: [{ start: 3, end: 5 }],
            track_ids: ["host"],
            clips: [],
            media_seals: {},
          },
        },
      }),
    );
    expect(
      (sent.at(-1)?.meta as { editing?: { start_sec: number } } | undefined)
        ?.editing?.start_sec,
    ).toBe(3);

    // Updating selected clip geometry updates editing bounds and resets idle timer
    act(() => {
      vi.advanceTimersByTime(10_000);
      useDawStore.setState({
        selection: { kind: "clip", id: "c1", trackId: "host" },
        project: {
          ...minimalProject(),
          clips: {
            clip_count: 1,
            tracks: {
              host: [
                {
                  id: "c1",
                  track_id: "host",
                  source_id: "s1",
                  source_start: 0,
                  source_end: 4,
                  timeline_start: 1,
                  timeline_end: 5,
                  kind: "speech",
                  muted: false,
                } as never,
              ],
            },
          },
        },
      });
    });
    expect(
      (
        sent.at(-1)?.meta as
          | { editing?: { start_sec: number; end_sec: number } }
          | undefined
      )?.editing,
    ).toEqual({
      start_sec: 1,
      end_sec: 5,
      track_id: "host",
      label: "Being edited",
    });

    act(() => {
      vi.advanceTimersByTime(10_000);
      useDawStore.setState({
        project: {
          ...minimalProject(),
          clips: {
            clip_count: 1,
            tracks: {
              host: [
                {
                  id: "c1",
                  track_id: "host",
                  source_id: "s1",
                  source_start: 0,
                  source_end: 6,
                  timeline_start: 1,
                  timeline_end: 7,
                  kind: "speech",
                  muted: false,
                } as never,
              ],
            },
          },
        },
      });
    });
    expect(
      (sent.at(-1)?.meta as { editing?: { end_sec: number } } | undefined)
        ?.editing?.end_sec,
    ).toBe(7);

    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    expect(
      (sent.at(-1)?.meta as { editing?: unknown } | undefined)?.editing,
    ).toBeNull();

    // Guest mode never publishes editing region
    const guestSent: Record<string, unknown>[] = [];
    act(() =>
      useDawStore.setState({
        guestMode: "editor",
        selection: {
          kind: "range",
          target: {
            kind: "exact_range",
            intervals: [{ start: 1, end: 4 }],
            track_ids: ["host"],
            clips: [],
            media_seals: {},
          },
        },
      }),
    );
    renderHook(() => usePresencePublisher((f) => guestSent.push(f), "Guest"));
    expect(
      guestSent.every((f) => (f.meta as { editing?: unknown }).editing == null),
    ).toBe(true);
  });
});
