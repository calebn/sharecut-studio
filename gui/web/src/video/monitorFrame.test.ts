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

  it("fits a camera that shows whole into its tile, beside one that fills its own", () => {
    const camera = (camera_id: string, width: number, height: number) => ({
      camera: videoCamera({
        camera_id,
        media: [videoCameraMedia({ quick_fp: camera_id, width, height })],
      }),
      quickFp: camera_id,
      tierDecision: { tier: "proxy_540p" as const },
    });
    const plan = planMonitorFrame({
      layout: "split_2up",
      aspectRatio: "16:9",
      cameraIds: ["wide", "phone"],
      cameras: [camera("wide", 1920, 1080), camera("phone", 1080, 1920)],
      cropOf: (id) => ({ cx: 0.2, cy: 0.5, zoom: 2, whole: id === "phone" }),
    });
    expect(plan.slots.map((slot) => slot.fit)).toEqual(["cover", "contain"]);
    // The crop beside it plays no part.
    expect(plan.slots[1]?.sourceUv).toEqual({ u0: 0, v0: 0, u1: 1, v1: 1 });
  });
});
