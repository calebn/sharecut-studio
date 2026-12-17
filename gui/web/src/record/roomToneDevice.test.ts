import { afterEach, describe, expect, it, vi } from "vitest";
import { inputDeviceKey } from "./roomToneDevice";

function streamOf(
  settings: MediaTrackSettings,
  label = "",
): Pick<MediaStream, "getAudioTracks"> {
  const track = { getSettings: () => settings, label } as MediaStreamTrack;
  return { getAudioTracks: () => [track] };
}

const SALT = "s1|p1";

const key = (settings: MediaTrackSettings, label = "", salt = SALT) =>
  inputDeviceKey(streamOf(settings, label) as MediaStream, salt);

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

  it("differs between sessions and participants and matches within one", async () => {
    const mic = { deviceId: "mic-a" };
    const first = await key(mic, "", "s1|p1");
    expect(await key(mic, "", "s1|p1")).toBe(first);
    expect(await key(mic, "", "s2|p1")).not.toBe(first);
    expect(await key(mic, "", "s1|p2")).not.toBe(first);
  });

  it("is null for the default id with no group, whatever the label", async () => {
    expect(await key({ deviceId: "default" }, "Built-in")).toBeNull();
    expect(await key({ deviceId: "", groupId: "" }, "Built-in")).toBeNull();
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
    expect(await inputDeviceKey(null, SALT)).toBeNull();
    expect(await inputDeviceKey({} as MediaStream, SALT)).toBeNull();
    expect(
      await inputDeviceKey(
        {
          getAudioTracks: () => [],
        } as unknown as MediaStream,
        SALT,
      ),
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
      await inputDeviceKey(
        { getAudioTracks: () => [track] } as MediaStream,
        SALT,
      ),
    ).toBeNull();
  });
});

describe("inputDeviceKey for the default input", () => {
  const listed = (devices: Partial<MediaDeviceInfo>[] | Error) => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        enumerateDevices:
          devices instanceof Error
            ? vi.fn().mockRejectedValue(devices)
            : vi
                .fn()
                .mockResolvedValue(
                  devices.map((d) => ({ kind: "audioinput", ...d })),
                ),
      },
    });
  };

  afterEach(() => {
    Reflect.deleteProperty(navigator, "mediaDevices");
  });

  it("gives the default entry and the same mic picked explicitly one key", async () => {
    listed([
      { deviceId: "default", groupId: "g1", label: "Default - Studio Mic" },
      { deviceId: "abc123", groupId: "g1", label: "Studio Mic" },
    ]);
    const viaDefault = await key(
      { deviceId: "default", groupId: "g1" },
      "Default - Studio Mic",
    );
    const explicit = await key(
      { deviceId: "abc123", groupId: "g1" },
      "Studio Mic",
    );
    expect(viaDefault).toMatch(/^[0-9a-f]{32}$/);
    expect(viaDefault).toBe(explicit);
  });

  it("resolves the communications entry the same way", async () => {
    listed([
      {
        deviceId: "communications",
        groupId: "g1",
        label: "Communications - Headset",
      },
      { deviceId: "hs1", groupId: "g1", label: "Headset" },
    ]);
    expect(
      await key(
        { deviceId: "communications", groupId: "g1" },
        "Communications - Headset",
      ),
    ).toBe(await key({ deviceId: "hs1", groupId: "g1" }, "Headset"));
  });

  it("narrows several inputs of one group by the label", async () => {
    listed([
      { deviceId: "default", groupId: "g1", label: "Default - Mic B" },
      { deviceId: "a", groupId: "g1", label: "Mic A" },
      { deviceId: "b", groupId: "g1", label: "Mic B" },
    ]);
    expect(
      await key({ deviceId: "default", groupId: "g1" }, "Default - Mic B"),
    ).toBe(await key({ deviceId: "b", groupId: "g1" }, "Mic B"));
  });

  it("keeps the group and label key when the browser cannot say which input it is", async () => {
    listed([
      { deviceId: "default", groupId: "g1", label: "Default - Mic" },
      { deviceId: "a", groupId: "g1", label: "Mic A" },
      { deviceId: "b", groupId: "g1", label: "Mic B" },
    ]);
    const unresolved = await key(
      { deviceId: "default", groupId: "g1" },
      "Default - Mic",
    );
    listed(new Error("denied"));
    expect(
      await key({ deviceId: "default", groupId: "g1" }, "Default - Mic"),
    ).toBe(unresolved);
    expect(unresolved).not.toBe(
      await key({ deviceId: "a", groupId: "g1" }, "Mic A"),
    );
  });
});
