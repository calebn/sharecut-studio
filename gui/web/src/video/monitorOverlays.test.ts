import { describe, expect, it } from "vitest";
import {
  buildMonitorOverlaysFromList,
  buildMonitorOverlaysFromResponse,
  EMPTY_MONITOR_OVERLAY_BUNDLE,
  extractMonitorOverlays,
  planActiveMonitorOverlays,
  resolveOverlaySpeakerName,
  sanitizeOverlayText,
} from "./monitorOverlays";
import { overlayPreviewSeekSec } from "./videoOverlaysDraft";

describe("monitorOverlays pure adapter", () => {
  it("fails closed on null, malformed, or overlay-free projects", () => {
    expect(extractMonitorOverlays(null)).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);
    expect(extractMonitorOverlays("bad")).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);
    expect(
      extractMonitorOverlays({ tracks: [], program: { overlays: "bad" } }),
    ).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);
    expect(
      planActiveMonitorOverlays({
        bundle: EMPTY_MONITOR_OVERLAY_BUNDLE,
        playheadSec: 2,
        aspectRatio: "16:9",
      }).layers,
    ).toEqual([]);
  });

  it("resolves speaker names, sanitizes control characters, and hides host directories", () => {
    expect(sanitizeOverlayText(" \u0007Host\u001b Name \u007f ")).toBe(
      "Host Name",
    );

    const tracks = [
      { id: "trk-host", label: "Host Mic", speaker: "Alice\u0007 Vega" },
      { id: "trk-guest", label: "Guest Channel", speaker: "" },
    ];
    expect(resolveOverlaySpeakerName(tracks, "trk-host")).toBe("Alice Vega");
    expect(resolveOverlaySpeakerName(tracks, "Alice Vega")).toBe("Alice Vega");
    expect(resolveOverlaySpeakerName(tracks, "trk-guest")).toBe(
      "Guest Channel",
    );
    expect(resolveOverlaySpeakerName(tracks, "unknown-ref")).toBe(
      "unknown-ref",
    );

    const bundle = extractMonitorOverlays({
      timeline: {
        tracks,
        program: {
          overlays: [
            {
              id: "lt-1",
              kind: "lower_third",
              start: 1,
              end: 5,
              ref: "trk-host",
              subtitle: "Producer",
              z: 2,
            },
            {
              id: "br-1",
              kind: "broll",
              start: 3,
              end: 7,
              ref: "src-broll",
              z: -1,
              fit_mode: "contain",
            },
            {
              id: "bad-window",
              kind: "still",
              start: 5,
              end: 5,
              ref: "src-still",
            },
            {
              id: "__proto__",
              kind: "lower_third",
              start: 0,
              end: 2,
              ref: "trk-host",
            },
          ],
        },
      },
      sources: [
        {
          id: "src-broll",
          path: "/Users/caleb.secret/media/city-aerial.mp4",
          video: { width: 1080, height: 1920, rotation: 90 },
        },
      ],
    });

    expect(bundle.overlays).toHaveLength(2);
    expect(bundle.sourceDims["src-broll"]).toEqual([1920, 1080]);
    expect(bundle.mediaLabels["src-broll"]).toBe("city-aerial.mp4");

    const lt = bundle.overlays.find((o) => o.overlayId === "lt-1");
    expect(lt?.content.kind).toBe("lower_third");
    if (lt?.content.kind === "lower_third") {
      expect(lt.content.displayName).toBe("Alice Vega");
      expect(lt.content.subtitle).toBe("Producer");
    }

    // z=-1 comes before z=2 after shifting negative z cleanly
    const br = bundle.overlays.find((o) => o.overlayId === "br-1");
    expect(br?.row).toBe(0);
    expect(lt?.row).toBe(3);
  });

  it("draws a lower third again when its name, line or side changes", () => {
    const tracks = [
      { id: "t1", speaker: "t2", label: "" },
      { id: "t2", speaker: "Bo", label: "Guest" },
    ];
    const title = (text: object) =>
      buildMonitorOverlaysFromList(
        [
          {
            id: "a",
            kind: "lower_third",
            start: 0,
            end: 2,
            ref: "t2",
            ...text,
          },
        ],
        tracks,
      );
    const plain = title({});
    // The track with this id comes before a speaker with this name.
    expect(plain.overlays[0]?.content).toMatchObject({ displayName: "Bo" });
    expect(
      title({ name: "Bo Diaz", align: "right" }).overlays[0]?.content,
    ).toMatchObject({ displayName: "Bo Diaz", alignment: "right" });
    const looks = [
      plain,
      title({ name: "Bo Diaz" }),
      title({ subtitle: "Guest" }),
      title({ align: "right" }),
    ].map((bundle) => bundle.looks.a);
    expect(new Set(looks).size).toBe(4);
  });

  it("draws a title again when another one is up with it", () => {
    const title = (id: string, start: number, end: number, name = id) => ({
      id,
      kind: "lower_third",
      start,
      end,
      ref: "t1",
      name,
      z: id === "a" ? 0 : 1,
    });
    const onRow = (z: number) => [{ ...title("b", 2, 4), z }];
    const lookOfA = (...others: ReturnType<typeof title>[]) =>
      buildMonitorOverlaysFromList([title("a", 1, 3), ...others]).looks.a;
    const alone = lookOfA();
    expect(lookOfA(title("b", 3, 5), title("c", 0, 1))).toBe(alone);
    expect(lookOfA(title("b", 2.9999999999999996, 5))).toBe(alone);
    const looks = [
      alone,
      lookOfA(title("b", 2, 4)),
      lookOfA(...onRow(2)),
      lookOfA(title("b", 0, 4)),
      lookOfA(title("b", 2, 4, "A longer name")),
      // Over b, which stands over a.
      lookOfA(title("b", 2, 5), title("c", 4, 6)),
    ];
    expect(new Set(looks).size).toBe(looks.length);
  });

  it("plans aspect-aware rects, fade alpha, half-open windows, and z-order across ratios", () => {
    const bundle = buildMonitorOverlaysFromList(
      [
        {
          id: "still-top",
          kind: "still",
          start_sec: 2,
          end_sec: 6,
          ref: "img-chart",
          z: 5,
          fitMode: "contain",
          fadeInSec: 1,
          fadeOutSec: 1,
          media_path: "C:\\secret\\charts\\q4-revenue.png",
        },
        {
          id: "lt-main",
          kind: "lower_third",
          start_sec: 1,
          end_sec: 5,
          ref: "spk-1",
          z: 1,
          fadeInSec: 0.5,
          fadeOutSec: 0.5,
        },
      ],
      [{ id: "spk-1", speaker: "Jordan" }],
      {
        "img-chart": { width: 1600, height: 900 },
      },
    );

    expect(bundle.mediaLabels["img-chart"]).toBe("q4-revenue.png");

    // Half-open [start, end): active at start (1.0), half fade-in at 1.25, absent at end (6.0)
    const atStart = planActiveMonitorOverlays({
      bundle,
      playheadSec: 1,
      aspectRatio: "16:9",
    });
    expect(atStart.layers).toHaveLength(1);
    expect(atStart.layers[0]?.alpha).toBe(0);

    const midOverlap = planActiveMonitorOverlays({
      bundle,
      playheadSec: 2.5,
      aspectRatio: "9:16",
    });
    expect(midOverlap.layers.map((l) => l.overlay.overlayId)).toEqual([
      "lt-main",
      "still-top",
    ]);
    expect(midOverlap.layers[0]?.zIndex).toBe(0);
    expect(midOverlap.layers[1]?.zIndex).toBe(1);
    expect(midOverlap.layers[0]?.alpha).toBe(1);
    expect(midOverlap.layers[1]?.alpha).toBeCloseTo(0.5, 5);
    // 16:9 still inside 9:16 canvas uses letterboxed contain rect strictly inside 1080x1920
    expect(midOverlap.layers[1]?.rect.width).toBe(1080);
    expect(midOverlap.layers[1]?.rect.height).toBeLessThan(1920);

    for (const aspectRatio of ["16:9", "9:16", "1:1", "4:5"] as const) {
      const planned = planActiveMonitorOverlays({
        bundle,
        playheadSec: 3.5,
        aspectRatio,
      });
      expect(planned.layers).toHaveLength(2);
      for (const layer of planned.layers) {
        expect(layer.rect.x).toBeGreaterThanOrEqual(0);
        expect(layer.rect.y).toBeGreaterThanOrEqual(0);
        expect(layer.rect.x + layer.rect.width).toBeLessThanOrEqual(
          planned.canvasWidth,
        );
        expect(layer.rect.y + layer.rect.height).toBeLessThanOrEqual(
          planned.canvasHeight,
        );
      }
    }

    const afterEnd = planActiveMonitorOverlays({
      bundle,
      playheadSec: 6,
      aspectRatio: "16:9",
    });
    expect(afterEnd.layers).toEqual([]);
  });

  it("extracts project.video.program overlays and builds from OverlayEntryResponse[] with speaker & dim resolution", () => {
    const fromVideoProgram = extractMonitorOverlays({
      tracks: [{ id: "trk-host", speaker: "Maya" }],
      video: {
        program: {
          overlays: [
            {
              id: "lt-video",
              kind: "lower_third",
              start: 1,
              end: 4,
              ref: "trk-host",
              z: 0,
            },
          ],
        },
      },
    });
    expect(fromVideoProgram.overlays).toHaveLength(1);
    const ltVideo = fromVideoProgram.overlays[0];
    if (ltVideo?.content.kind === "lower_third") {
      expect(ltVideo.content.displayName).toBe("Maya");
    }

    const fromApiEntries = buildMonitorOverlaysFromResponse(
      [
        {
          id: "ov-api-lt",
          kind: "lower_third",
          start_sec: 0,
          end_sec: 4,
          duration_sec: 4,
          ref: "trk-host",
          z: -1,
        },
        {
          id: "ov-api-broll",
          kind: "broll",
          start_sec: 2,
          end_sec: 6,
          duration_sec: 4,
          ref: "src-broll",
          z: 2,
          media_path: "/Users/host/private/demo.mp4",
        },
      ],
      {
        tracks: [{ id: "trk-host", speaker: "Maya" }],
        sources: [
          {
            id: "src-broll",
            video: { width: 1080, height: 1920, rotation: 270 },
          },
        ],
      },
    );
    expect(fromApiEntries.overlays).toHaveLength(2);
    expect(fromApiEntries.sourceDims["src-broll"]).toEqual([1920, 1080]);
    expect(fromApiEntries.mediaLabels["src-broll"]).toBe("demo.mp4");
    expect(fromApiEntries.overlays[0]?.row).toBe(0);
    expect(fromApiEntries.overlays[1]?.row).toBe(3);
  });

  it("lands at full opacity (alpha === 1) or peak midpoint (alpha > 0) when pairing overlayPreviewSeekSec with planActiveMonitorOverlays", () => {
    const bundle = buildMonitorOverlaysFromResponse(
      [
        {
          id: "ov-std",
          kind: "lower_third",
          start_sec: 1.0,
          end_sec: 5.0,
          duration_sec: 4.0,
          ref: "trk-host",
          z: 0,
        },
        {
          id: "ov-short",
          kind: "lower_third",
          start_sec: 10.0,
          end_sec: 10.4,
          duration_sec: 0.4,
          ref: "trk-host",
          z: 0,
        },
      ],
      { tracks: [{ id: "trk-host", speaker: "Maya" }] },
    );

    // At exact start_sec, default 0.25s fade-in yields alpha === 0.
    const atExactStart = planActiveMonitorOverlays({
      bundle,
      playheadSec: 1.0,
      aspectRatio: "16:9",
    });
    expect(atExactStart.layers[0]?.alpha).toBe(0);

    // Standard >= 0.6s overlay seeks to startSec + 0.30s -> alpha === 1.
    const stdSeek = overlayPreviewSeekSec(1.0, 5.0);
    expect(stdSeek).toBe(1.3);
    const stdPlanned = planActiveMonitorOverlays({
      bundle,
      playheadSec: stdSeek,
      aspectRatio: "16:9",
    });
    expect(stdPlanned.layers).toHaveLength(1);
    expect(stdPlanned.layers[0]?.alpha).toBe(1);

    // Short < 0.6s overlay seeks to midpoint -> peak alpha > 0.
    const shortSeek = overlayPreviewSeekSec(10.0, 10.4);
    expect(shortSeek).toBe(10.2);
    const shortPlanned = planActiveMonitorOverlays({
      bundle,
      playheadSec: shortSeek,
      aspectRatio: "16:9",
    });
    expect(shortPlanned.layers).toHaveLength(1);
    expect(shortPlanned.layers[0]?.alpha).toBeGreaterThan(0);
  });
});
