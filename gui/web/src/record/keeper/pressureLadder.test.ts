import { describe, expect, it } from "vitest";
import {
  assessPressure,
  livePictureOffLine,
  lowerRung,
  type PressureReading,
  videoLoadLine,
} from "./pressureLadder";

const calm: PressureReading = {
  computePressure: "nominal",
  lostFrameRatio: 0,
  batteryLevel: 1,
  batteryCharging: false,
};

describe("lowerRung", () => {
  it("goes down one size at a time, then ends the video", () => {
    expect(lowerRung("K3", "1080p30", 1080)).toBe("720p30");
    expect(lowerRung("K3", "720p30", 1080)).toBe("360p30");
    expect(lowerRung("K3", "360p30", 1080)).toBe("audio-only");
    expect(lowerRung("K3", "audio-only", 1080)).toBe("audio-only");
    expect(lowerRung("K4", "1080p30", 1080)).toBe("audio-only");
  });

  it("passes over a size that isn't smaller than what the camera gives", () => {
    expect(lowerRung("K3", "1080p30", 720)).toBe("360p30");
    expect(lowerRung("K3", "1080p30", 480)).toBe("360p30");
    expect(lowerRung("K3", "1080p30", 360)).toBe("audio-only");
    expect(lowerRung("K3", "1080p30", null)).toBe("720p30");
  });
});

describe("assessPressure", () => {
  it.each<[string, Partial<PressureReading>, object]>([
    ["nothing", {}, {}],
    ["a fair processor", { computePressure: "fair" }, {}],
    ["a serious one", { computePressure: "serious" }, { busy: "serious" }],
    ["a critical one", { computePressure: "critical" }, { busy: "critical" }],
    ["some lost pictures", { lostFrameRatio: 0.08 }, { busy: "serious" }],
    ["not yet half of them", { lostFrameRatio: 0.49 }, { busy: "serious" }],
    ["most", { lostFrameRatio: 0.5 }, { busy: "critical" }],
    [
      "both, by the worse one",
      { computePressure: "serious", lostFrameRatio: 0.6 },
      { busy: "critical" },
    ],
    ["a low battery", { batteryLevel: 0.15 }, { battery: "serious" }],
    ["an almost empty one", { batteryLevel: 0.05 }, { battery: "critical" }],
    ["one that charges", { batteryLevel: 0.02, batteryCharging: true }, {}],
    [
      "a browser that tells nothing",
      {
        computePressure: null,
        lostFrameRatio: null,
        batteryLevel: null,
        batteryCharging: null,
      },
      {},
    ],
  ])("reads %s", (_name, over, found) => {
    expect(assessPressure({ ...calm, ...over })).toEqual({
      busy: null,
      battery: null,
      ...found,
    });
  });
});

it("says what happened in plain words", () => {
  expect(videoLoadLine({ rung: "720p30", reason: "busy" })).toBe(
    "This device is busy, so your video is now 720p. Your audio isn't affected.",
  );
  expect(videoLoadLine({ rung: "360p30", reason: "battery" })).toBe(
    "The battery is low, so your video is now 360p. Your audio isn't affected.",
  );
  expect(videoLoadLine({ rung: "audio-only", reason: "busy" })).toBe(
    "This device is too busy to record video, so your video stopped. Your audio isn't affected. Video records again in the next take.",
  );
  expect(videoLoadLine({ rung: "audio-only", reason: "battery" })).toBe(
    "The battery is almost empty, so your video stopped. Your audio isn't affected. Video records again in the next take.",
  );
  expect(livePictureOffLine("busy")).toBe(
    "Live pictures are off until this take ends, because this device is busy. Your recording goes on.",
  );
  expect(livePictureOffLine("battery")).toBe(
    "Live pictures are off until this take ends, because the battery is low. Your recording goes on.",
  );
});
