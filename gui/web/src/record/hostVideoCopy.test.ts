import { describe, expect, it } from "vitest";
import { hostVideoAlert, hostVideoLines } from "./hostVideoCopy";

type Facts = Parameters<typeof hostVideoLines>[0];

const GB = 1_000_000_000;
const none = {
  waiting: 0,
  on_timeline: 0,
  failed: 0,
  free_bytes: 500 * GB,
  takes: [],
  reserve_bytes: 2 * 1024 ** 3,
};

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
    saving: false,
    stuck: false,
    stopped: null,
    takeIndex: 0,
    status: none,
    faulty: false,
    load: [],
    ...over,
  });

const RECORDED = "Your camera is recorded into the project in each take.";
const DECLINED =
  "You're not being recorded in this room, so your video isn't either.";

describe("hostVideoLines", () => {
  it("says the same before and during a take", () => {
    expect(lines()).toEqual([RECORDED]);
    expect(lines({ takeOpen: true, saving: true })).toEqual([RECORDED]);
    expect(lines({ takeOpen: true })).toEqual([RECORDED]);
    // Until the server has said how full the disk is.
    expect(lines({ status: null })).toEqual([]);
    expect(lines({ status: null, takeOpen: true, saving: true })).toEqual([
      RECORDED,
    ]);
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
    expect(lines({ saving: true })).toEqual([
      "Saving the end of your video to the project. Keep this page open.",
    ]);
    expect(lines({ saving: true, stuck: true })).toEqual([
      expect.stringMatching(/can't be saved to the project right now\./),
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
    [
      "busy",
      "Your video stopped recording, because this computer was too busy. Your audio is still recording. Your camera is recorded again in the next take.",
      "Your video stopped before the end of the take, because this computer was too busy.",
    ],
    [
      "battery",
      "Your video stopped recording, because this computer's battery was almost empty. Your audio is still recording. Plug it in before the next take to record your camera again.",
      "Your video stopped before the end of the take, because this computer's battery was almost empty.",
    ],
  ] as const)("says why it stopped: %s", (stopped, during, after) => {
    const facts = { declined: false, takeOpen: true, stopped, faulty: true };
    expect(hostVideoAlert(facts)).toBe(during);
    expect(hostVideoAlert({ ...facts, takeOpen: false })).toBeNull();
    expect(hostVideoAlert({ ...facts, declined: true })).toBeNull();
    // Once: the Alert slot has it.
    expect(lines({ stopped, takeOpen: true })).toEqual([]);
    expect(lines({ stopped, status: { ...none, on_timeline: 1 } })).toEqual([
      after,
      "Your video is on the timeline.",
    ]);
  });

  it("says what a busy computer did, beside what is recorded", () => {
    const load = ["This device is busy, so your video is now 720p."];
    expect(lines({ takeOpen: true, load })).toEqual([RECORDED, ...load]);
    expect(lines({ takeOpen: true, load, cameraOn: false })).toEqual([]);
  });

  it("says that the browser had trouble, once", () => {
    const line =
      "Some of your video couldn't be recorded. Your audio isn't affected.";
    const facts = { declined: false, takeOpen: true, stopped: null };
    expect(hostVideoAlert({ ...facts, faulty: true })).toBe(
      `${line} Pause and resume to record your camera again.`,
    );
    expect(hostVideoAlert({ ...facts, faulty: false })).toBeNull();
    expect(lines({ faulty: true, takeOpen: true })).toEqual([]);
    expect(lines({ faulty: true })).toEqual([line]);
    expect(lines({ faulty: true, stopped: "failed" })).not.toContain(line);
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
    expect(
      lines({
        discarded: true,
        stopped: "behind",
        status: { ...none, on_timeline: 1 },
      }),
    ).toEqual(["You discarded this take, so its video isn't in the project."]);
    expect(lines({ discarded: true, takeOpen: true })).toEqual([RECORDED]);
  });

  it("says when the camera can't be recorded here", () => {
    expect(lines({ preflight: preflight("unsupported_browser") })).toEqual([
      "This app or browser can't record your camera, so only your audio is recorded. To record your camera next time, open ShareCut Studio in a current Chrome, Edge or Safari on this computer.",
    ]);
  });

  it("says that the camera won't be recorded exactly when the server would refuse", () => {
    const low =
      "This computer is almost out of space, so your camera won't be recorded. Your audio will. Free up some space before the next take.";
    const reserve = none.reserve_bytes;
    const with_ = (free_bytes: number) => ({ ...none, free_bytes });
    expect(lines({ status: with_(reserve - 1) })).toEqual([low]);
    expect(lines({ status: with_(reserve) })[0]).toBe(RECORDED);
    expect(
      lines({ status: { ...with_(reserve - 1), on_timeline: 1 } }),
    ).toEqual(["Your video is on the timeline.", low]);
    // The line about the last take asks for the space already.
    expect(
      lines({ status: with_(reserve - 1), stopped: "disk_full" }),
    ).toHaveLength(1);
    // It is being recorded: space was freed since the last look.
    expect(
      lines({ status: with_(reserve - 1), takeOpen: true, saving: true }),
    ).toEqual([RECORDED]);
  });

  it("says in a take that has video that a camera now off isn't recorded any more", () => {
    const off =
      "Your camera isn't recorded in this take any more. Turn it on to record it again.";
    const facts = { cameraOn: false, takeOpen: true, takeIndex: 1 };
    const status = { ...none, waiting: 1, takes: [1] };
    expect(lines({ ...facts, status })).toEqual([off]);
    expect(lines({ ...facts, status, preflight: null })).toEqual([off]);
    expect(lines({ ...facts, status: { ...status, takes: [0] } })).toEqual([]);
    expect(lines({ ...facts, status, declined: true })).toEqual([]);
    expect(lines({ ...facts, status, cameraOn: true })).toEqual([RECORDED]);
    expect(lines({ ...facts, status, takeOpen: false })).not.toContain(off);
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
