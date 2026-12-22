import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useOutputRouteName } from "../audio/outputRoute";
import {
  MAX_PICTURE_NUDGE_MS,
  PICTURE_NUDGE_STORAGE_KEY,
  pictureNudgeMs,
  setPictureNudgeMs,
  usePictureNudgeMs,
} from "./pictureNudge";

describe("the picture nudge", () => {
  let label = "Default - Speakers";
  const devices = Object.assign(new EventTarget(), {
    enumerateDevices: vi.fn(async () => [
      { kind: "audioinput", deviceId: "default", label: "Default - Mic" },
      { kind: "audiooutput", deviceId: "default", label },
    ]),
  });
  beforeEach(() => {
    localStorage.clear();
    label = "Default - Speakers";
    vi.stubGlobal("navigator", { mediaDevices: devices });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("keeps one figure for each output and follows a change of output", async () => {
    const { result } = renderHook(() => usePictureNudgeMs());
    await waitFor(() => expect(devices.enumerateDevices).toHaveBeenCalled());
    act(() => setPictureNudgeMs(40));
    expect(result.current).toBe(40);

    label = "Default - AirPods";
    act(() => void devices.dispatchEvent(new Event("devicechange")));
    await waitFor(() => expect(result.current).toBe(0));
    act(() => setPictureNudgeMs(-250));
    expect(result.current).toBe(-250);

    label = "Default - Speakers";
    act(() => void devices.dispatchEvent(new Event("devicechange")));
    await waitFor(() => expect(result.current).toBe(40));
  });

  it("stays in range and survives a broken entry", () => {
    setPictureNudgeMs(900);
    expect(pictureNudgeMs()).toBe(MAX_PICTURE_NUDGE_MS);
    setPictureNudgeMs(Number.NaN);
    expect(pictureNudgeMs()).toBe(0);
    for (const broken of ["{", "null", "[]", '{"":"far"}']) {
      localStorage.setItem(PICTURE_NUDGE_STORAGE_KEY, broken);
      expect(pictureNudgeMs()).toBe(0);
    }
  });

  it("lasts until the page closes where the browser keeps nothing", () => {
    setPictureNudgeMs(0);
    const refuse = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new DOMException("full", "QuotaExceededError");
      });
    setPictureNudgeMs(60);
    expect(pictureNudgeMs()).toBe(60);
    refuse.mockRestore();
    setPictureNudgeMs(0);
    expect(pictureNudgeMs()).toBe(0);
    localStorage.setItem(PICTURE_NUDGE_STORAGE_KEY, "{}");
    expect(pictureNudgeMs()).toBe(0);
  });

  it("goes by the newest list of outputs when an older one comes in late", async () => {
    const answers: ((name: string) => void)[] = [];
    devices.enumerateDevices.mockImplementation(
      () =>
        new Promise((resolve) => {
          answers.push((name) =>
            resolve([
              { kind: "audiooutput", deviceId: "default", label: name },
            ]),
          );
        }),
    );
    const { result } = renderHook(() => useOutputRouteName());
    devices.dispatchEvent(new Event("devicechange"));
    const [first, second] = answers;
    await act(async () => second?.("AirPods"));
    await act(async () => first?.("Speakers"));
    expect(result.current).toBe("AirPods");
  });
});
