import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  CAMERA_BUSY_COPY,
  CAMERA_LOST_COPY,
  cameraVideoConstraints,
} from "./cameraPermission";
import { useCameraPermission } from "./useCameraPermission";

function makeFakeStream(deviceId = "cam-1") {
  const listeners = new Map<string, Set<() => void>>();
  const track = {
    stop: vi.fn(),
    getSettings: () => ({ deviceId }),
    addEventListener: vi.fn((type: string, cb: () => void) => {
      const set = listeners.get(type) ?? new Set();
      set.add(cb);
      listeners.set(type, set);
    }),
    removeEventListener: vi.fn((type: string, cb: () => void) => {
      listeners.get(type)?.delete(cb);
    }),
  };
  const stream = {
    getTracks: () => [track],
    getVideoTracks: () => [track],
  } as unknown as MediaStream;
  return {
    stream,
    track,
    emitEnded: () => {
      for (const cb of listeners.get("ended") ?? []) cb();
    },
  };
}

describe("useCameraPermission", () => {
  it("stays idle and never calls getUserMedia automatically on mount", async () => {
    const getUserMedia = vi.fn();
    const enumerateDevices = vi.fn(async () => []);
    const { result } = renderHook(() =>
      useCameraPermission({
        enabled: true,
        navigator: {
          mediaDevices: { getUserMedia, enumerateDevices },
        },
      }),
    );

    expect(result.current.status).toBe("idle");
    expect(result.current.stream).toBeNull();
    expect(getUserMedia).not.toHaveBeenCalled();
  });

  it("makes zero browser calls when enabled is false", async () => {
    const query = vi.fn();
    const getUserMedia = vi.fn();
    const enumerateDevices = vi.fn(async () => []);
    const { result } = renderHook(() =>
      useCameraPermission({
        enabled: false,
        navigator: {
          permissions: { query },
          mediaDevices: { getUserMedia, enumerateDevices },
        },
      }),
    );

    await act(async () => {
      const stream = await result.current.requestCamera();
      expect(stream).toBeNull();
    });

    expect(query).not.toHaveBeenCalled();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(enumerateDevices).not.toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
  });

  it("grants video-only camera on explicit request and stops tracks on stopCamera/unmount", async () => {
    const fake = makeFakeStream("cam-front");
    const getUserMedia = vi.fn(async () => fake.stream);
    const enumerateDevices = vi.fn(async () => [
      {
        kind: "videoinput",
        deviceId: "cam-front",
        label: "Front Cam",
        groupId: "g1",
      } as MediaDeviceInfo,
    ]);

    const { result, unmount } = renderHook(() =>
      useCameraPermission({
        enabled: true,
        navigator: {
          mediaDevices: { getUserMedia, enumerateDevices },
        },
      }),
    );

    await act(async () => {
      await result.current.requestCamera();
    });

    expect(getUserMedia).toHaveBeenCalledWith(cameraVideoConstraints());
    expect(result.current.status).toBe("granted");
    expect(result.current.selectedDeviceId).toBe("cam-front");
    expect(result.current.devices).toEqual([
      { deviceId: "cam-front", label: "Front Cam", groupId: "g1" },
    ]);

    act(() => {
      result.current.stopCamera();
    });
    expect(fake.track.stop).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("idle");
    expect(result.current.stream).toBeNull();

    const fake2 = makeFakeStream("cam-front");
    getUserMedia.mockResolvedValueOnce(fake2.stream);
    await act(async () => {
      await result.current.requestCamera();
    });
    unmount();
    expect(fake2.track.stop).toHaveBeenCalledTimes(1);
  });

  it("falls back from a stale deviceId on OverconstrainedError", async () => {
    const fallback = makeFakeStream("cam-default");
    const getUserMedia = vi
      .fn()
      .mockRejectedValueOnce(
        new DOMException("missing", "OverconstrainedError"),
      )
      .mockResolvedValueOnce(fallback.stream);

    const { result } = renderHook(() =>
      useCameraPermission({
        enabled: true,
        deviceId: "cam-stale",
        navigator: {
          mediaDevices: {
            getUserMedia,
            enumerateDevices: async () => [],
          },
        },
      }),
    );

    await act(async () => {
      await result.current.requestCamera();
    });

    expect(getUserMedia).toHaveBeenNthCalledWith(
      1,
      cameraVideoConstraints("cam-stale"),
    );
    expect(getUserMedia).toHaveBeenNthCalledWith(2, cameraVideoConstraints());
    expect(result.current.status).toBe("granted");
    expect(result.current.staleDeviceId).toBe("cam-stale");
    expect(result.current.selectedDeviceId).toBe("cam-default");
  });

  it("surfaces denied, busy, and lost track states with clean guidance", async () => {
    const denied = makeFakeStream();
    const getUserMedia = vi
      .fn()
      .mockRejectedValueOnce(new DOMException("blocked", "NotAllowedError"))
      .mockRejectedValueOnce(new DOMException("busy", "NotReadableError"))
      .mockResolvedValueOnce(denied.stream);

    const permListeners = new Set<() => void>();
    const addPermListener = vi.fn((_t: string, cb: () => void) =>
      permListeners.add(cb),
    );
    const removePermListener = vi.fn((_t: string, cb: () => void) =>
      permListeners.delete(cb),
    );
    const permStatus = {
      state: "prompt" as PermissionState,
      addEventListener: addPermListener,
      removeEventListener: removePermListener,
    } as unknown as PermissionStatus;

    const { result } = renderHook(() =>
      useCameraPermission({
        enabled: true,
        navigator: {
          permissions: { query: async () => permStatus },
          mediaDevices: {
            getUserMedia,
            enumerateDevices: async () => [],
          },
        },
      }),
    );

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("denied");

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("error");
    expect(result.current.copy).toBe(CAMERA_BUSY_COPY);

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("granted");

    act(() => {
      denied.emitEnded();
    });
    expect(result.current.status).toBe("lost");
    expect(result.current.copy).toBe(CAMERA_LOST_COPY);
    expect(denied.track.stop).toHaveBeenCalledTimes(1);

    await waitFor(() => {
      expect(addPermListener).toHaveBeenCalled();
    });
  });

  describe("with a camera that is slow at 1080p", () => {
    /** Gives *fps* pictures a second at 1080p and *fps720* at 720p. */
    async function open(
      fps: number,
      fps720: number,
      apply: () => Promise<void> = async () => undefined,
    ) {
      const { stream, track } = makeFakeStream();
      let shown = { height: 1080, frameRate: fps };
      const applyConstraints = vi.fn(async (asked: MediaTrackConstraints) => {
        await apply();
        const { ideal } = asked.height as { ideal: number };
        shown = { height: ideal, frameRate: ideal === 720 ? fps720 : fps };
      });
      Object.assign(track, { applyConstraints, getSettings: () => shown });
      const { result } = renderHook(() =>
        useCameraPermission({
          navigator: { mediaDevices: { getUserMedia: async () => stream } },
        }),
      );
      return { applyConstraints, result, track, shown: () => shown };
    }

    it.each([
      ["takes 720p where that is faster", 5, 30, 1, 720],
      ["goes back to 1080p where 720p is no faster", 15, 15, 2, 1080],
      ["asks a camera that is fast enough for nothing", 24, 60, 0, 1080],
    ])("%s", async (_name, fps, fps720, asks, height) => {
      const camera = await open(fps, fps720);
      await act(() => camera.result.current.requestCamera());
      expect(camera.result.current.status).toBe("granted");
      expect(camera.applyConstraints).toHaveBeenCalledTimes(asks);
      expect(camera.shown().height).toBe(height);
      if (asks > 0) {
        expect(camera.applyConstraints.mock.calls[0]?.[0]).toEqual({
          width: { ideal: 1280 },
          height: { ideal: 720 },
          frameRate: { ideal: 30 },
        });
      }
    });

    it("says that the camera is gone when it was unplugged meanwhile", async () => {
      const camera = await open(5, 30, async () => {
        Object.assign(camera.track, { readyState: "ended" });
      });
      await act(() => camera.result.current.requestCamera());
      expect(camera.result.current.status).toBe("lost");
      expect(camera.result.current.stream).toBeNull();
    });

    it("lets go of the camera at once when it is turned off meanwhile", async () => {
      const camera = await open(5, 30, () => new Promise(() => undefined));
      await act(async () => {
        void camera.result.current.requestCamera();
      });
      expect(camera.applyConstraints).toHaveBeenCalledTimes(1);
      act(() => camera.result.current.stopCamera());
      expect(camera.track.stop).toHaveBeenCalled();
      expect(camera.result.current.status).toBe("idle");
    });

    it("goes on with what it had when the camera refuses", async () => {
      const camera = await open(5, 30, () => Promise.reject(new Error("no")));
      await act(() => camera.result.current.requestCamera());
      expect(camera.result.current.status).toBe("granted");
      expect(camera.shown().height).toBe(1080);
    });

    it("doesn't wait long for a camera that never answers", async () => {
      vi.useFakeTimers();
      try {
        const camera = await open(5, 30, () => new Promise(() => undefined));
        await act(async () => {
          void camera.result.current.requestCamera();
          await vi.advanceTimersByTimeAsync(2900);
        });
        expect(camera.result.current.status).toBe("prompting");
        expect(camera.result.current.promptSlow).toBe(false);
        await act(() => vi.advanceTimersByTimeAsync(100));
        expect(camera.result.current.status).toBe("granted");
      } finally {
        vi.useRealTimers();
      }
    });
  });

  it("stops tracks cleanly if enabled flips to false or resolves after unmount", async () => {
    let resolveGum!: (stream: MediaStream) => void;
    const fake = makeFakeStream("cam-async");
    const getUserMedia = vi.fn(
      () =>
        new Promise<MediaStream>((resolve) => {
          resolveGum = resolve;
        }),
    );

    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useCameraPermission({
          enabled,
          navigator: {
            mediaDevices: {
              getUserMedia,
              enumerateDevices: async () => [],
            },
          },
        }),
      { initialProps: { enabled: true } },
    );

    let pendingRequest!: Promise<MediaStream | null>;
    act(() => {
      pendingRequest = result.current.requestCamera();
    });
    expect(result.current.status).toBe("prompting");

    rerender({ enabled: false });
    await act(async () => {
      resolveGum(fake.stream);
      const out = await pendingRequest;
      expect(out).toBeNull();
    });

    expect(fake.track.stop).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("idle");
  });

  it("resets dead stream when enabled toggles true -> false -> true and tracks deviceId prop changes", async () => {
    const first = makeFakeStream("cam-1");
    const second = makeFakeStream("cam-2");
    const getUserMedia = vi
      .fn()
      .mockResolvedValueOnce(first.stream)
      .mockResolvedValueOnce(second.stream);

    const { result, rerender } = renderHook(
      ({ enabled, deviceId }: { enabled: boolean; deviceId?: string }) =>
        useCameraPermission({
          enabled,
          deviceId,
          navigator: {
            mediaDevices: {
              getUserMedia,
              enumerateDevices: async () => [],
            },
          },
        }),
      { initialProps: { enabled: true, deviceId: "cam-1" } },
    );

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("granted");
    expect(result.current.stream).toBe(first.stream);

    rerender({ enabled: false, deviceId: "cam-1" });
    expect(first.track.stop).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("idle");
    expect(result.current.stream).toBeNull();

    // Toggling enabled back to true must NOT resurrect the stopped MediaStream.
    rerender({ enabled: true, deviceId: "cam-2" });
    expect(result.current.status).toBe("idle");
    expect(result.current.stream).toBeNull();
    expect(result.current.selectedDeviceId).toBe("cam-2");

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(getUserMedia).toHaveBeenNthCalledWith(
      2,
      cameraVideoConstraints("cam-2"),
    );
  });

  it("stops live stream when PermissionStatus changes to denied and clears denied when unblocked", async () => {
    const live = makeFakeStream("cam-live");
    const getUserMedia = vi.fn(async () => live.stream);
    const permListeners = new Set<() => void>();
    const permObj: {
      state: PermissionState;
      addEventListener: (_t: string, cb: () => void) => void;
      removeEventListener: (_t: string, cb: () => void) => void;
    } = {
      state: "prompt",
      addEventListener: (_t, cb) => permListeners.add(cb),
      removeEventListener: (_t, cb) => permListeners.delete(cb),
    };

    const { result } = renderHook(() =>
      useCameraPermission({
        enabled: true,
        navigator: {
          permissions: {
            query: async () => permObj as unknown as PermissionStatus,
          },
          mediaDevices: {
            getUserMedia,
            enumerateDevices: async () => [],
          },
        },
      }),
    );

    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("granted");

    // Browser revokes permission -> live tracks stop and status becomes lost.
    act(() => {
      permObj.state = "denied";
      for (const cb of permListeners) cb();
    });
    expect(live.track.stop).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("lost");
    expect(result.current.stream).toBeNull();

    // If user later grants access via site settings after a denied state, allow re-request.
    getUserMedia.mockRejectedValueOnce(
      new DOMException("blocked", "NotAllowedError"),
    );
    await act(async () => {
      await result.current.requestCamera();
    });
    expect(result.current.status).toBe("denied");

    act(() => {
      permObj.state = "granted";
      for (const cb of permListeners) cb();
    });
    expect(result.current.status).toBe("idle");
  });
});
