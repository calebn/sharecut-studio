import { describe, expect, it } from "vitest";
import {
  DEFAULT_FRAME_RATE,
  frameRateOptions,
  pickedOption,
  savedFrameRate,
} from "./exportFrameRates";

const labels = (...args: Parameters<typeof frameRateOptions>) =>
  frameRateOptions(...args).map((option) => option.label);

describe("export frame rates", () => {
  it("lists the usual rates and marks the cameras' own", () => {
    expect(
      labels(DEFAULT_FRAME_RATE, { num: 30000, den: 1001, fps: 29.97 }),
    ).toEqual([
      "23.976 fps",
      "24 fps",
      "25 fps",
      "29.97 fps, like your cameras",
      "30 fps",
      "50 fps",
      "59.94 fps",
      "60 fps",
    ]);
  });

  it("adds a saved or camera rate that is not usual, in its place", () => {
    const options = labels({ num: 48, den: 1 }, { num: 15, den: 1, fps: 15 });
    expect(options[0]).toBe("15 fps, like your cameras");
    expect(options.indexOf("48 fps")).toBe(options.indexOf("50 fps") - 1);
  });

  it("finds the saved rate also when it is written another way", () => {
    const saved = { num: 60, den: 2 };
    expect(pickedOption(frameRateOptions(saved, null), saved)).toBe("30/1");
  });

  it("reads the saved rate of one aspect", () => {
    const outputs = [
      { aspect: "16:9" as const, fps_num: 25, fps_den: 1 },
      { aspect: "1:1" as const, fps_num: 60, fps_den: 1 },
    ];
    expect(savedFrameRate(outputs, "16:9")).toEqual({ num: 25, den: 1 });
    expect(savedFrameRate(outputs, "9:16")).toBe(DEFAULT_FRAME_RATE);
  });
});
