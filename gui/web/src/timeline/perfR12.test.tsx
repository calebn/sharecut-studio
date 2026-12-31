import { render, renderHook, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  automaticSpansOf,
  envelopeGainAt,
  gainBreakpoints,
  muteSpansOf,
  type VolumePoint,
} from "../audio/gainCurve";
import { withWaitingPosts } from "../comments/waitingPosts";
import { useToastDock } from "../feedback/toastDock";
import type { OutboxRow, OutboxView } from "../state/outboxStore";
import { clipRow, sampleComment } from "../test/fixtures";
import type { AppliedEditRecord, AutomationPoint } from "../types/project";
import { AppliedMuteLayer } from "./AppliedMuteLayer";
import { ClipGainDips } from "./ClipGainDips";
import { clipGainDips, clipGainDipsInWindow } from "./clipGainOverlay";
import { windowedIntervals } from "./intervalWindow";
import { MarkerLaneHost } from "./MarkerLaneHost";

const noop = () => {};

function naiveEnvelopeGainAt(
  points: readonly VolumePoint[],
  sec: number,
): number {
  const first = points[0];
  if (!first) return 1;
  if (points.length === 1 || sec < first.time) return first.value;
  for (let index = 1; index < points.length; index++) {
    const left = points[index - 1]!;
    const right = points[index]!;
    if (right.time === left.time || sec >= right.time) continue;
    return (
      left.value +
      ((sec - left.time) * (right.value - left.value)) /
        (right.time - left.time)
    );
  }
  return points[points.length - 1]!.value;
}

describe("Round 12 FE perf parity & invariants (#7571)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    delete document.documentElement.dataset.shell;
  });

  it("useToastDock settles without an infinite idle rAF loop and wakes on resize", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      frames.push(cb);
      return frames.length;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});
    const player = document.createElement("div");
    player.className = "stage-frame-player";
    player.getBoundingClientRect = () => new DOMRect(0, 760, 1024, 40);
    const region = document.createElement("div");
    const card = document.createElement("div");
    card.getBoundingClientRect = () => new DOMRect(40, 660, 310, 62);
    region.append(card);
    document.body.append(player, region);

    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    expect(frames.length).toBeLessThanOrEqual(1);
    let safety = 0;
    while (frames.length > 0 && safety < 5) {
      safety += 1;
      frames.shift()?.(safety * 16);
    }
    expect(safety).toBeLessThan(3);
    expect(frames).toHaveLength(0);

    window.dispatchEvent(new Event("resize"));
    expect(frames).toHaveLength(1);
    frames.shift()?.(100);
    expect(frames).toHaveLength(0);

    // Stepping data-detent or transitioncancel wakes layout cleanly too.
    const sheet = document.createElement("div");
    sheet.className = "sys-inspector sys-inspector--phone";
    document.body.append(sheet);
    await Promise.resolve();
    expect(frames.length).toBeLessThanOrEqual(1);
    while (frames.length > 0) frames.shift()?.(116);
    sheet.dataset.detent = "half";
    await Promise.resolve();
    expect(frames).toHaveLength(1);
    frames.shift()?.(132);
    document.dispatchEvent(new Event("transitioncancel"));
    expect(frames).toHaveLength(1);
    frames.shift()?.(148);
    unmount();
  });

  it("gainCurve fast-empty mute/auto spans and binary-search envelopeGainAt/gainBreakpoints match linear reference", () => {
    expect(muteSpansOf(undefined)).toEqual([]);
    expect(muteSpansOf([])).toEqual([]);
    expect(automaticSpansOf(undefined)).toEqual([]);
    expect(automaticSpansOf([])).toEqual([]);

    const points: VolumePoint[] = [];
    for (let i = 0; i < 1000; i += 1) {
      const t = i * 5;
      points.push({ time: t, value: 0.2 + (i % 7) * 0.1 });
      if (i % 50 === 10) {
        // Step hold duplicate time
        points.push({ time: t, value: 0.8 });
      }
    }
    const probes = [
      -5,
      0,
      50,
      50 - 1e-7,
      50 + 1e-7,
      2500,
      4995,
      6000,
      Number.NaN,
    ];
    for (const sec of probes) {
      expect(envelopeGainAt(points, sec)).toBe(
        naiveEnvelopeGainAt(points, sec),
      );
    }

    const withNaN: VolumePoint[] = [
      ...points.slice(0, 12),
      { time: Number.NaN, value: 0.4 },
      ...points.slice(12, 20),
    ];
    expect(envelopeGainAt(withNaN, 15)).toBe(naiveEnvelopeGainAt(withNaN, 15));

    const fadeClip = {
      timelineStartSec: 45,
      timelineEndSec: 120,
      fadeInSec: 1,
      fadeOutSec: 1,
      fadeInCurve: "linear" as const,
      fadeOutCurve: "linear" as const,
    };
    const bp = gainBreakpoints(points, fadeClip, 48, 55);
    expect(bp).toContain(50);
    expect(bp).toContain(50 - 1e-6);
  });

  it("clipGainDipsInWindow matches full clipGainDips filtering across 1,500 clips and handles NaN bounds", () => {
    const clips = Array.from({ length: 1500 }, (_, i) =>
      clipRow({
        id: `c-${i}`,
        track_id: "t1",
        timeline_start: i * 4,
        timeline_end: i * 4 + 3.5,
        source_start: i * 4,
        source_end: i * 4 + 3.5,
        fade_in_ms: i % 3 === 0 ? 400 : 0,
        fade_out_ms: i % 5 === 0 ? 500 : 0,
        mute_regions:
          i % 10 === 0 ? [{ start_s: i * 4 + 1, end_s: i * 4 + 1.5 }] : [],
      }),
    );
    const points: VolumePoint[] = [
      { time: 0, value: 1 },
      { time: 2000, value: 0.5 },
      { time: 6000, value: 1 },
    ];
    const all = clipGainDips(clips, points);
    for (const [s, e] of [
      [0, 20],
      [1990, 2030],
      [5900, 6010],
      [9000, 9100],
    ] as const) {
      const expected = all.filter((dip) => {
        const from = dip.points[0]!.time;
        const to = dip.points[dip.points.length - 1]!.time;
        return to >= s && from <= e;
      });
      expect(clipGainDipsInWindow(clips, points, s, e)).toEqual(expected);
    }

    const autoPoints: AutomationPoint[] = points.map((p, i) => ({
      id: `p-${i}`,
      ...p,
    }));
    const consoleError = vi
      .spyOn(console, "error")
      .mockImplementation(() => {});
    const { rerender } = render(
      <ClipGainDips
        clips={clips.slice(0, 200)}
        points={autoPoints}
        start={0}
        pxPerSecond={10}
        width={100}
        height={72}
      />,
    );
    expect(screen.getAllByTestId("clip-gain-dip").length).toBeGreaterThan(0);
    rerender(
      <ClipGainDips
        clips={clips.slice(0, 200)}
        points={autoPoints}
        start={0}
        pxPerSecond={0}
        width={0}
        height={72}
      />,
    );
    expect(screen.queryByTestId("clip-gain-dip")).toBeNull();
    expect(consoleError).not.toHaveBeenCalled();
  });

  it("windowedIntervals, AppliedMuteLayer, and MarkerLaneHost preserve exact order and retained selections", () => {
    const unsorted = [
      { id: "m3", start: 100, end: 110 },
      { id: "m1", start: 10, end: 50 },
      { id: "m2", start: 20, end: 25 },
      { id: "m4", start: 10, end: 12 },
    ];
    for (const [lo, hi] of [
      [0, 15],
      [22, 24],
      [40, 105],
      [200, 300],
    ] as const) {
      const expected = unsorted.filter(
        (x, i) => i === 0 || (x.end >= lo && x.start <= hi),
      );
      const actual = windowedIntervals(
        unsorted,
        (x) => x.start,
        (x) => x.end,
        lo,
        hi,
        (x) => x.end >= lo && x.start <= hi,
        0,
      );
      expect(actual).toEqual(expected);
    }

    const clip = clipRow({
      id: "mc1",
      track_id: "t1",
      timeline_start: 0,
      timeline_end: 500,
      source_start: 0,
      source_end: 500,
    });
    const muteRec = (id: string, at: number): AppliedEditRecord => ({
      id,
      operation: "approve_edits",
      params: { mute: true },
      applied_at: "2026-12-31T00:00:00Z",
      reason: null,
      track_ids: ["t1"],
      source_start: at,
      source_end: at + 2,
      timeline_start: at,
      timeline_end: at + 2,
      restore: { state: "ready" },
    });
    const mutes = [muteRec("r-late", 400), muteRec("r-early", 10)];
    render(
      <AppliedMuteLayer
        records={mutes}
        clips={[clip]}
        trackId="t1"
        zoomPxPerSec={10}
        selectedId="r-late"
        onSelect={noop}
        viewWindow={{ leftPx: 0, rightPx: 200 }}
      />,
    );
    expect(
      document.querySelector('[data-applied-mute-id="r-early"]'),
    ).not.toBeNull();
    expect(
      document.querySelector('[data-applied-mute-id="r-late"]'),
    ).not.toBeNull();

    render(
      <MarkerLaneHost
        chapters={[]}
        socialClips={[]}
        comments={[]}
        selected={[]}
        zoomPxPerSec={10}
        width={5000}
        duration={500}
        readOnly
        clippingFlags={[
          { id: "cf-in", trackId: "t1", label: "Host", start: 5, end: 6 },
          {
            id: "cf-out",
            trackId: "t1",
            label: "Host",
            start: 400,
            end: 401,
          },
        ]}
        onSelectChapter={noop}
        onSelectSocial={noop}
        onSelectComment={noop}
        visibleRangePx={{ startPx: 0, endPx: 200 }}
      />,
    );
    expect(document.querySelectorAll(".clipping-marker")).toHaveLength(1);
    expect(
      screen.getByRole("button", { name: /Clipping on/i }),
    ).toBeInTheDocument();
  });

  it("withWaitingPosts indexes landed parents via Map and aggregates multiple waiting replies", () => {
    const landed = [
      sampleComment({
        id: "c1",
        timeline_start: 10,
        replies: [
          {
            id: "g-cccccccccccccccccccccccccccccccc",
            body: "done",
            author: "Host",
            created_at: "2026-12-31T00:00:00Z",
          },
        ],
      }),
      sampleComment({ id: "c2", timeline_start: 30 }),
    ];
    const reply = (id: string, parent: string): OutboxRow => ({
      id,
      kind: "reply",
      parent_comment_id: parent,
      body: `Reply ${id}`,
      author: "Ana",
      created_at: Date.parse("2026-12-31T00:01:00Z"),
    });
    const outbox: OutboxView = {
      rows: [
        reply("cccccccccccccccccccccccccccccccc", "c1"),
        reply("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "c1"),
        reply("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "c1"),
      ],
      returned: [],
      sending: new Set(["bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]),
      loaded: true,
    };
    const merged = withWaitingPosts(landed, outbox);
    expect(
      merged.waitingReplies.get("c1")?.map((x) => [x.row.id, x.state]),
    ).toEqual([
      ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "waiting"],
      ["bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "sending"],
    ]);
  });
});
