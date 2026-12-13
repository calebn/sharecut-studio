import { describe, expect, it } from "vitest";
import { MAX_CONTENT_PX } from "../utils/timelineZoom.generated";
import { planFollowUi } from "./followPlan";
import {
  expectedPlayheadSec,
  followDetail,
  followerPlayRate,
  isLocalPresenceClient,
  isObservingClient,
  isProgrammaticScroll,
  leaderRate,
  type NudgeClock,
  planCorrection,
  remotePlayheadSec,
  remotePresenceClients,
  resolveFollowTarget,
  viewportToZoomScroll,
  withProgrammaticScroll,
  zoomScrollToViewport,
} from "./followSync";

describe("followSync", () => {
  it("clamps remote playhead ghosts", () => {
    const t = (v: number) => ({
      meta: { transport: { playing: false, playhead_sec: v, rate: 1 } },
    });
    expect(remotePlayheadSec({ playhead_sec: 5 }, 60)).toBe(5);
    expect(remotePlayheadSec({ playhead_sec: 5, ...t(7) }, 60)).toBe(7);
    expect(remotePlayheadSec(t(1e9), 60)).toBe(60);
    expect(remotePlayheadSec(t(-3), 60)).toBe(0);
    expect(remotePlayheadSec(t(Number.NaN), 60)).toBeNull();
    expect(remotePlayheadSec({ playhead_sec: Infinity }, 60)).toBeNull();
    expect(remotePlayheadSec({}, 60)).toBeNull();
    expect(remotePlayheadSec({ playhead_sec: 5 }, 0)).toBe(0);
    expect(remotePlayheadSec({ playhead_sec: 5, ...t(Number.NaN) }, 60)).toBe(
      5,
    );
    expect(remotePlayheadSec({ playhead_sec: 5, ...t(Infinity) }, 60)).toBe(5);
    expect(
      remotePlayheadSec({ playhead_sec: null, ...t(Number.NaN) }, 60),
    ).toBeNull();
    expect(remotePlayheadSec({ playhead_sec: 500 }, Number.NaN)).toBe(500);
    expect(remotePlayheadSec({ playhead_sec: -2 }, Number.NaN)).toBe(0);
  });

  it("extrapolates a playing playhead and clamps", () => {
    const t = {
      playing: true,
      playhead_sec: 10,
      rate: 1,
      stamped_ns: 1_000_000_000,
    };
    expect(expectedPlayheadSec(t, 2000, 60)).toBeCloseTo(11, 5);
    expect(expectedPlayheadSec({ ...t, playing: false }, 5000, 60)).toBe(10);
    expect(expectedPlayheadSec(t, 2000, 10.2)).toBeCloseTo(10.2, 5);
  });

  it("extrapolates stamped ghosts at the leader rate and holds paused/unstamped positions", () => {
    const meta = {
      transport: {
        playing: true,
        playhead_sec: 10,
        rate: 1.5,
        stamped_ns: 1e9,
      },
    };
    expect(remotePlayheadSec({ meta }, 60, 2000)).toBe(11.5);
    expect(remotePlayheadSec({ meta }, 11, 2000)).toBe(11);
    expect(
      remotePlayheadSec(
        { meta: { transport: { ...meta.transport, playing: false } } },
        60,
        2000,
      ),
    ).toBe(10);
    expect(
      remotePlayheadSec(
        { meta: { transport: { playing: true, playhead_sec: 10, rate: 1 } } },
        60,
        2000,
      ),
    ).toBe(10);
  });

  it("clamps a leader's published rate to signed leader scan bounds", () => {
    expect(leaderRate(1.5)).toBe(1.5);
    expect(leaderRate(4)).toBe(4);
    expect(leaderRate(100)).toBe(4);
    expect(leaderRate(0.01)).toBe(1);
    expect(leaderRate(0.75)).toBe(1);
    expect(leaderRate(-1)).toBe(-1);
    expect(leaderRate(-2)).toBe(-2);
    expect(leaderRate(-4)).toBe(-4);
    expect(leaderRate(-100)).toBe(-4);
    expect(leaderRate(-0.5)).toBe(-1);
    for (const bad of [
      0,
      Number.NaN,
      Number.POSITIVE_INFINITY,
      "2",
      null,
      undefined,
    ]) {
      expect(leaderRate(bad)).toBe(1);
    }
    const t = { playing: true, playhead_sec: 10, rate: 50, stamped_ns: 1e9 };
    expect(expectedPlayheadSec(t, 2000, 600)).toBe(14);
    const rev = { playing: true, playhead_sec: 10, rate: -2, stamped_ns: 1e9 };
    expect(expectedPlayheadSec(rev, 2000, 600)).toBe(8);
  });

  it("never asks a follower's player for more than ±4x while correcting", () => {
    expect(followerPlayRate(4 * 1.03)).toBe(4);
    expect(followerPlayRate(2 * 1.03)).toBeCloseTo(2.06, 9);
    expect(followerPlayRate(0.97)).toBe(0.97);
    expect(followerPlayRate(-4 * 1.03)).toBe(-4);
    expect(followerPlayRate(-2 * 1.03)).toBeCloseTo(-2.06, 9);
    expect(followerPlayRate(-0.97)).toBe(-0.97);
  });

  it("plans seek / nudge / none by drift band", () => {
    const clock: NudgeClock = { startedAt: null };
    expect(planCorrection(1, 1.4, undefined, 0, clock).action).toBe("seek");
    expect(planCorrection(1, 1.12, undefined, 0, clock)).toEqual({
      action: "nudge",
      rate: 1.03,
    });
    expect(planCorrection(1, 1.02, undefined, 0, clock)).toEqual({
      action: "none",
    });
  });

  it("seeks after a nudge lasts more than 1s", () => {
    const clock: NudgeClock = { startedAt: null };
    expect(planCorrection(1, 1.12, undefined, 0, clock).action).toBe("nudge");
    expect(planCorrection(1, 1.12, undefined, 1001, clock)).toEqual({
      action: "seek",
      toSec: 1.12,
    });
  });

  it("converts viewport to zoom and scroll", () => {
    const { zoomPxPerSec, scrollLeft } = viewportToZoomScroll(
      { start_sec: 10, end_sec: 20 },
      200,
      60,
    );
    expect(zoomPxPerSec).toBe(20);
    expect(scrollLeft).toBe(200);
  });

  it("round-trips a viewport through zoom and scroll", () => {
    const viewport = zoomScrollToViewport(200, 20, 200);
    expect(viewport).toEqual({ start_sec: 10, end_sec: 20 });
    expect(viewportToZoomScroll(viewport, 200, 60)).toEqual({
      zoomPxPerSec: 20,
      scrollLeft: 200,
    });
  });

  it("clamps a leader's zoom to this session's ceiling and scrolls to their start", () => {
    // 1 ms over 1200 px wants 1.2M px/s; a 60 s session stops at 12,000.
    expect(
      viewportToZoomScroll({ start_sec: 30, end_sec: 30.001 }, 1200, 60),
    ).toEqual({ zoomPxPerSec: 12000, scrollLeft: 30 * 12000 });
    // An hour-long session caps content at MAX_CONTENT_PX.
    const hour = viewportToZoomScroll(
      { start_sec: 10, end_sec: 10.01 },
      1200,
      3600,
    );
    expect(hour.zoomPxPerSec).toBeCloseTo(MAX_CONTENT_PX / 3600, 6);
    expect(hour.scrollLeft).toBeCloseTo((10 * MAX_CONTENT_PX) / 3600, 3);
  });

  it("shifts a padded viewport to 0 instead of shrinking it (#385)", () => {
    // 150px before 0 at 10px/s in a 400px view: still a 40 s window.
    expect(zoomScrollToViewport(-150, 10, 400)).toEqual({
      start_sec: 0,
      end_sec: 40,
    });
    // Unmeasured (no timeline element) and far before 0: never negative.
    expect(zoomScrollToViewport(-7800, 10, 0)).toEqual({
      start_sec: 0,
      end_sec: 60,
    });
  });

  it("never publishes a span under the server's minimum", () => {
    // 48px at 48,000px/s is a 1 ms span; float subtraction can land under it.
    const v = zoomScrollToViewport(33600, 48000, 48);
    expect(v.start_sec).toBeCloseTo(0.7, 12);
    expect(v.end_sec - v.start_sec).toBeGreaterThanOrEqual(0.001);
    // A span far under the minimum is widened to it.
    const tiny = zoomScrollToViewport(33600, 48000, 1);
    expect(tiny.end_sec - tiny.start_sec).toBeGreaterThanOrEqual(0.001);
  });

  it("publishes a deep-zoomed viewport under the old 0.1 s floor", () => {
    // 1200px at 48,000px/s is a 25 ms window.
    const v = zoomScrollToViewport(48000, 48000, 1200);
    expect(v.start_sec).toBeCloseTo(1, 12);
    expect(v.end_sec - v.start_sec).toBeCloseTo(0.025, 9);
  });

  it("treats a following client as observing", () => {
    expect(isObservingClient({ meta: { following: "host" } })).toBe(true);
    expect(isObservingClient({ meta: { following: null } })).toBe(false);
    expect(isObservingClient({ meta: {} })).toBe(false);
  });

  it("hides the roster until local client id is known", () => {
    const clients = [
      { client_id: "me", last_seen_ns: Date.now() * 1e6 },
      { client_id: "them", last_seen_ns: Date.now() * 1e6 },
    ];
    expect(remotePresenceClients(clients, null, Date.now())).toEqual([]);
    expect(
      remotePresenceClients(clients, "me", Date.now()).map((c) => c.client_id),
    ).toEqual(["them"]);
  });

  it("hides the guest-rewritten form of the local viewer id", () => {
    const now = Date.now() * 1e6;
    const clients = [
      { client_id: "guest-statuesq-viewer-c0fd30de", last_seen_ns: now },
      { client_id: "guest-statuesq-viewer-997f058f", last_seen_ns: now },
    ];
    expect(
      remotePresenceClients(clients, "viewer-c0fd30de", Date.now()).map(
        (c) => c.client_id,
      ),
    ).toEqual(["guest-statuesq-viewer-997f058f"]);
    expect(
      isLocalPresenceClient(
        "guest-statuesq-viewer-c0fd30de",
        "viewer-c0fd30de",
      ),
    ).toBe(true);
  });

  it("walks a follow chain to the live root leader", () => {
    const now = Date.now();
    const clients = [
      {
        client_id: "a",
        last_seen_ns: now * 1e6,
        meta: { following: "b" },
      },
      {
        client_id: "b",
        last_seen_ns: now * 1e6,
        meta: {
          following: "c",
          transport: { playing: true, playhead_sec: 3, rate: 1 },
        },
      },
      {
        client_id: "c",
        last_seen_ns: now * 1e6,
        meta: { transport: { playing: true, playhead_sec: 9, rate: 1 } },
      },
    ];
    expect(resolveFollowTarget(clients, "a", now)?.client_id).toBe("c");
  });

  it("returns null for a stale or cyclic follow target", () => {
    const now = Date.now();
    expect(resolveFollowTarget([], "gone", now)).toBeNull();
    const cycle = [
      {
        client_id: "a",
        last_seen_ns: now * 1e6,
        meta: { following: "b" },
      },
      {
        client_id: "b",
        last_seen_ns: now * 1e6,
        meta: { following: "a" },
      },
    ];
    expect(resolveFollowTarget(cycle, "a", now)).toBeNull();
  });

  it("plans host desktop follow for tab, audition, and monitor maps", () => {
    const plan = planFollowUi(
      {
        tab: "comments",
        audition: "fx",
        viewer_mute: ["host"],
        solo: ["guest"],
      },
      { guestShare: false, breakpoint: "desktop" },
    );
    expect(plan.apply.stage).toEqual({ stage: "review", section: "queue" });
    expect(plan.apply.audition).toBe("fx");
    expect(plan.apply.viewerMute).toEqual({ host: true });
    expect(plan.apply.soloTracks).toEqual({ guest: true });
    expect(plan.degraded).toEqual({});
  });

  it("degrades guest follow for host-only tabs and non-Mix audition", () => {
    const pipeline = planFollowUi(
      { tab: "pipeline", audition: "fx", viewer_mute: ["host"], solo: ["g"] },
      { guestShare: true, breakpoint: "desktop" },
    );
    expect(pipeline.apply.stage).toBeUndefined();
    expect(pipeline.degraded.tab).toBe("pipeline");
    expect(pipeline.degraded.audition).toBe("fx");
    expect(pipeline.apply.audition).toBe("mix");
    expect(pipeline.apply.viewerMute).toBeUndefined();
    expect(pipeline.apply.soloTracks).toBeUndefined();

    const mix = planFollowUi(
      { tab: "transcript", audition: "mix" },
      { guestShare: true, breakpoint: "desktop" },
    );
    expect(mix.apply.stage).toEqual({ stage: "edit" });
    expect(mix.apply.audition).toBe("mix");
    expect(mix.degraded.audition).toBeUndefined();

    const omitted = planFollowUi(
      { tab: "transcript" },
      { guestShare: true, breakpoint: "desktop" },
    );
    expect(omitted.apply.audition).toBe("mix");
    expect(omitted.degraded.audition).toBeUndefined();
  });

  it("ignores removed tabs instead of applying empty chrome", () => {
    const plan = planFollowUi(
      { tab: "mix" as never, audition: "fx" },
      { guestShare: false, breakpoint: "desktop" },
    );
    expect(plan.apply.stage).toBeUndefined();
    expect(plan.apply.audition).toBe("fx");
    expect(plan.degraded.tab).toBeUndefined();
  });

  it("takes a guest to the Queue when the host is on it", () => {
    for (const role of ["commenter", "viewer", "editor"] as const) {
      const plan = planFollowUi(
        { tab: "impact" },
        { guestShare: true, breakpoint: "desktop", role },
      );
      expect(plan.degraded.tab).toBeUndefined();
      expect(plan.apply.stage).toEqual({ stage: "review", section: "queue" });
    }
  });

  it("maps leader tabs to stages on a phone", () => {
    const comments = planFollowUi(
      { tab: "comments" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(comments.apply.stage).toEqual({
      stage: "review",
      section: "queue",
    });
    const tighten = planFollowUi(
      { tab: "tighten" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(tighten.apply.stage).toEqual({ stage: "review", section: "queue" });
    const guest = planFollowUi(
      { tab: "comments" },
      { guestShare: true, breakpoint: "phone", role: "commenter" },
    );
    expect(guest.degraded.tab).toBeUndefined();
    const text = planFollowUi(
      { tab: "transcript" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(text.apply.stage).toEqual({ stage: "edit" });
  });

  it("follows the leader's phone surface in Edit", () => {
    const text = planFollowUi(
      { tab: "transcript", mobile_mode: "text" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(text.apply.editSurface).toBe("text");
    const timeline = planFollowUi(
      { tab: "transcript", mobile_mode: "timeline" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(timeline.apply.editSurface).toBe("lanes");
    const review = planFollowUi(
      { tab: "comments", mobile_mode: "listen" },
      { guestShare: false, breakpoint: "phone" },
    );
    expect(review.apply.editSurface).toBeUndefined();
  });

  it("degrades a stage the guest link cannot open", () => {
    const viewer = planFollowUi(
      { tab: "transcript" },
      { guestShare: true, breakpoint: "desktop", role: "viewer" },
    );
    expect(viewer.apply.stage).toBeUndefined();
    expect(viewer.degraded.tab).toBe("transcript");
  });

  it("formats follow degrade strings", () => {
    const label = (t: string) => (t === "pipeline" ? "Pipeline" : t);
    expect(
      followDetail({ tab: "pipeline", audition: "fx" }, label, false),
    ).toBe("in Pipeline (host-only) · auditioning FX");
    expect(followDetail({ audition: "raw" }, label, true)).toBe(
      "Listening in Mix · auditioning RAW",
    );
    expect(followDetail({}, label, true)).toBeUndefined();
  });

  it("holds programmatic scroll across animation frames", async () => {
    withProgrammaticScroll(() => {
      expect(isProgrammaticScroll()).toBe(true);
    });
    expect(isProgrammaticScroll()).toBe(true);
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => resolve());
    });
    expect(isProgrammaticScroll()).toBe(false);
  });
});
