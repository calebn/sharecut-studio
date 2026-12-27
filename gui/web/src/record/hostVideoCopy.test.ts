import { describe, expect, it } from "vitest";
import { hostVideoLines } from "./hostVideoCopy";
import { NO_HOST_VIDEO } from "./hostVideoWriter";

type Facts = Parameters<typeof hostVideoLines>[0];

const GB = 1_000_000_000;
const none = { waiting: 0, on_timeline: 0, failed: 0, free_bytes: 500 * GB };

const preflight = (k4Reason: string | null = null) =>
  ({
    capabilities: { k4Reason },
    storage: { estimatedBytesNeeded: 4.5 * GB },
  }) as Facts["preflight"];

const lines = (over: Partial<Facts> = {}) =>
  hostVideoLines({
    declined: false,
    cameraOn: true,
    takeOpen: false,
    discarded: false,
    preflight: preflight(),
    state: NO_HOST_VIDEO,
    status: none,
    faulty: false,
    ...over,
  });

const RECORDED = "Your camera is recorded into the project in each take.";
const DECLINED =
  "You're not being recorded in this room, so your video isn't either.";

describe("hostVideoLines", () => {
  it("says the same before and during a take", () => {
    expect(lines()).toEqual([RECORDED]);
    const live = { ...NO_HOST_VIDEO, saving: true };
    expect(lines({ takeOpen: true, state: live })).toEqual([RECORDED]);
    expect(lines({ takeOpen: true, state: NO_HOST_VIDEO })).toEqual([RECORDED]);
  });

  it("says nothing of a camera that is off or not looked at yet", () => {
    expect(lines({ cameraOn: false })).toEqual([]);
    expect(lines({ cameraOn: false, takeOpen: true })).toEqual([]);
    expect(lines({ cameraOn: false, declined: true })).toEqual([]);
    expect(lines({ cameraOn: false, declined: true, takeOpen: true })).toEqual(
      [],
    );
    expect(lines({ preflight: null, status: null })).toEqual([]);
    expect(lines({ preflight: preflight("camera_denied") })).toEqual([]);
  });

  it("follows the video onto the timeline", () => {
    const saving = { ...NO_HOST_VIDEO, saving: true };
    expect(lines({ state: saving })).toEqual([
      "Saving the end of your video to the project. Keep this page open.",
    ]);
    const next =
      "Your video is saved to the project and goes on the timeline next.";
    expect(lines({ status: { ...none, waiting: 1, on_timeline: 2 } })).toEqual([
      next,
    ]);
    expect(
      lines({ status: { ...none, on_timeline: 2 }, cameraOn: false }),
    ).toEqual(["Your video is on the timeline."]);
    expect(lines({ status: { ...none, failed: 1, on_timeline: 1 } })).toEqual([
      "Your video is on the timeline.",
      "Some of your video couldn't be added to the timeline.",
    ]);
  });

  it.each([
    [
      "disk_full",
      "Your video stopped recording, because this computer is almost out of space. Your audio is still recording. Free up some space, then pause and resume to record your camera again.",
      "Your video stopped before the end of the take, because this computer is almost out of space. Free up some space before the next take.",
    ],
    [
      "behind",
      "Your video stopped recording, because this computer couldn't save it fast enough. Your audio is still recording. Pause and resume to record your camera again.",
      "Your video stopped before the end of the take, because this computer couldn't save it fast enough.",
    ],
    [
      "failed",
      "Your video stopped recording, because it couldn't be saved. Your audio is still recording. Pause and resume to record your camera again.",
      "Your video stopped before the end of the take, because it couldn't be saved.",
    ],
  ] as const)("says why it stopped: %s", (stopped, during, after) => {
    const state = { saving: false, stopped, held: true };
    expect(lines({ state, takeOpen: true })).toEqual([during]);
    expect(lines({ state, status: { ...none, on_timeline: 1 } })).toEqual([
      after,
      "Your video is on the timeline.",
    ]);
  });

  it("says that the browser had trouble, once", () => {
    const line =
      "Some of your video couldn't be recorded. Your audio isn't affected.";
    expect(lines({ faulty: true, takeOpen: true })).toEqual([line]);
    const state = { saving: false, stopped: "failed", held: true } as const;
    expect(lines({ faulty: true, state, takeOpen: true })).not.toContain(line);
  });

  it("says nothing false to a host who isn't recorded", () => {
    expect(lines({ declined: true, takeOpen: true })).toEqual([DECLINED]);
    expect(lines({ declined: true })).toEqual([DECLINED]);
    // They declined after a take that has their video.
    expect(
      lines({ declined: true, status: { ...none, on_timeline: 1 } }),
    ).toEqual(["Your video is on the timeline.", DECLINED]);
  });

  it("says that a discarded take has no video, and nothing older", () => {
    const state = { saving: false, stopped: "behind", held: true } as const;
    expect(
      lines({ discarded: true, state, status: { ...none, on_timeline: 1 } }),
    ).toEqual(["You discarded this take, so its video isn't in the project."]);
    expect(lines({ discarded: true, takeOpen: true })).toEqual([RECORDED]);
  });

  it("says when the camera can't be recorded here", () => {
    expect(lines({ preflight: preflight("unsupported_browser") })).toEqual([
      "This app or browser can't record your camera, so only your audio is recorded. To record your camera next time, open ShareCut Studio in a current Chrome, Edge or Safari on this computer.",
    ]);
    expect(
      lines({
        preflight: preflight("storage_below_reserve"),
        status: { ...none, free_bytes: 1 },
      }),
    ).toEqual([
      "This computer is almost out of space, so your camera isn't recorded. Your audio is. Free up some space before the next take.",
    ]);
  });

  it("warns between takes of a disk that may not hold the next one", () => {
    const status = { ...none, free_bytes: 6 * GB };
    const warning =
      "An hour with your camera on needs about 6.6 GB of free space on this computer, and it has 6.0 GB. Free up some space, or turn your camera off.";
    expect(lines({ status })).toEqual([RECORDED, warning]);
    expect(lines({ status: { ...status, on_timeline: 1 } })).toEqual([
      "Your video is on the timeline.",
      warning,
    ]);
    expect(lines({ status, takeOpen: true })).toEqual([RECORDED]);
    expect(lines({ status, cameraOn: false })).toEqual([]);
  });
});
