import { describe, expect, it } from "vitest";
import { inputDeviceKey } from "./roomToneDevice";

function streamOf(
  settings: MediaTrackSettings,
  label = "",
): Pick<MediaStream, "getAudioTracks"> {
  const track = { getSettings: () => settings, label } as MediaStreamTrack;
  return { getAudioTracks: () => [track] };
}

const key = (settings: MediaTrackSettings, label = "") =>
  inputDeviceKey(streamOf(settings, label) as MediaStream);

describe("inputDeviceKey", () => {
  it("is a truncated hex digest of the browser's device id", async () => {
    const first = await key({ deviceId: "mic-a" });
    expect(first).toMatch(/^[0-9a-f]{32}$/);
    expect(await key({ deviceId: "mic-a", groupId: "other" })).toBe(first);
    expect(await key({ deviceId: "mic-b" })).not.toBe(first);
  });

  it("never carries the id or label itself", async () => {
    const value = await key({ deviceId: "secret-id" }, "My Studio Mic");
    expect(value).not.toContain("secret");
    expect(value).not.toContain("Studio");
  });

  it("falls back to the group and label for the default or an empty id", async () => {
    const byLabel = await key(
      { deviceId: "default", groupId: "g1" },
      "Built-in",
    );
    expect(byLabel).toMatch(/^[0-9a-f]{32}$/);
    expect(await key({ deviceId: "", groupId: "g1" }, "Built-in")).toBe(
      byLabel,
    );
    expect(await key({ deviceId: "default", groupId: "g1" }, "USB")).not.toBe(
      byLabel,
    );
    expect(
      await key({ deviceId: "default", groupId: "g1" }, "Built-in"),
    ).not.toBe(await key({ deviceId: "default", groupId: "g1" }));
  });

  it("is null when the browser tells nothing", async () => {
    expect(await key({})).toBeNull();
    expect(await key({ deviceId: "default" })).toBeNull();
    expect(await inputDeviceKey(null)).toBeNull();
    expect(await inputDeviceKey({} as MediaStream)).toBeNull();
    expect(
      await inputDeviceKey({
        getAudioTracks: () => [],
      } as unknown as MediaStream),
    ).toBeNull();
  });

  it("is null when reading the settings throws", async () => {
    const track = {
      getSettings: () => {
        throw new Error("gone");
      },
      label: "",
    } as unknown as MediaStreamTrack;
    expect(
      await inputDeviceKey({ getAudioTracks: () => [track] } as MediaStream),
    ).toBeNull();
  });
});
