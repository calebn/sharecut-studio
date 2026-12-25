import { describe, expect, it } from "vitest";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { planMonitorFrame } from "./monitorFrame";

describe("planMonitorFrame", () => {
  it.each([
    ["fp-wide", (9 / 16) ** 2],
    ["fp-upright", 1],
  ])("crops the camera's file on screen, %s", (quickFp, shownWidth) => {
    const camera = videoCamera({
      media: [
        videoCameraMedia({ quick_fp: "fp-wide", width: 1920, height: 1080 }),
        videoCameraMedia({ quick_fp: "fp-upright", width: 1080, height: 1920 }),
      ],
    });
    const plan = planMonitorFrame({
      layout: "single",
      aspectRatio: "9:16",
      cameraIds: ["cam-a"],
      cameras: [{ camera, quickFp, tierDecision: { tier: "proxy_540p" } }],
      cropOf: () => ({ cx: 0.4, cy: 0.5, zoom: 1 }),
    });
    const uv = plan.slots[0]?.sourceUv;
    expect(uv && uv.u1 - uv.u0).toBeCloseTo(shownWidth);
  });
});
