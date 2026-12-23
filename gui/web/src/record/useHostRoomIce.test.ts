import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { RecordIceServersPayload } from "../api/sharesRecord";
import {
  HOST_ICE_RETRIES,
  HOST_ICE_RETRY_MS,
  useHostRoomIce,
} from "./useHostRoomIce";

const load = vi.hoisted(() =>
  vi.fn<
    (path: string, signal?: AbortSignal) => Promise<RecordIceServersPayload>
  >(),
);
vi.mock("../api", () => ({ loadHostIceServers: load }));

const stun = [{ urls: ["stun:stun.example.test:3478"] }];
function answer(
  liveMedia: "mesh" | "sfu" | null,
  ok = true,
): RecordIceServersPayload {
  return { iceServers: stun, expiresAtMs: null, hasTurn: false, liveMedia, ok };
}

beforeEach(() => {
  vi.useFakeTimers();
  load.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

async function settle() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

it("holds the monitor until the host says how the room's media travels", async () => {
  load.mockResolvedValueOnce(answer("sfu"));
  const { result } = renderHook(() => useHostRoomIce("/ep.sharecut", "room"));
  expect(result.current.ready).toBe(false);
  expect(result.current.liveMedia).toBe("mesh");
  await settle();
  expect(result.current).toMatchObject({
    ready: true,
    liveMedia: "sfu",
    iceServers: stun,
  });
  expect(load).toHaveBeenCalledTimes(1);
});

it("opens on the mesh when the request fails, and asks again", async () => {
  load
    .mockResolvedValueOnce(answer(null, false))
    .mockResolvedValueOnce(answer("sfu"));
  const { result } = renderHook(() => useHostRoomIce("/ep.sharecut", "room"));
  await settle();
  expect(result.current).toMatchObject({ ready: true, liveMedia: "mesh" });
  await act(async () => {
    vi.advanceTimersByTime(HOST_ICE_RETRY_MS);
  });
  await settle();
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.liveMedia).toBe("sfu");
  await act(async () => {
    vi.advanceTimersByTime(HOST_ICE_RETRY_MS * 3);
  });
  expect(load).toHaveBeenCalledTimes(2);
});

it("takes an older host's silence as the mesh and asks no more", async () => {
  load.mockResolvedValueOnce(answer(null));
  const { result } = renderHook(() => useHostRoomIce("/ep.sharecut", "room"));
  await settle();
  expect(result.current).toMatchObject({ ready: true, liveMedia: "mesh" });
  await act(async () => {
    vi.advanceTimersByTime(HOST_ICE_RETRY_MS * 3);
  });
  expect(load).toHaveBeenCalledTimes(1);
});

it("needs nothing without an open room, and forgets the last room's answer", async () => {
  load.mockResolvedValueOnce(answer("sfu"));
  const { result, rerender } = renderHook(
    ({ session }: { session: string | null }) =>
      useHostRoomIce("/ep.sharecut", session),
    { initialProps: { session: null as string | null } },
  );
  expect(result.current).toMatchObject({
    ready: true,
    refreshIceServers: undefined,
  });
  expect(load).not.toHaveBeenCalled();
  rerender({ session: "room" });
  await settle();
  expect(result.current.liveMedia).toBe("sfu");
  load.mockReturnValueOnce(new Promise(() => undefined));
  rerender({ session: "room2" });
  expect(result.current).toMatchObject({ ready: false, liveMedia: "mesh" });
});

it("counts its retries afresh when the room opens again", async () => {
  load.mockResolvedValue(answer(null, false));
  const { rerender } = renderHook(
    ({ session }: { session: string | null }) =>
      useHostRoomIce("/ep.sharecut", session),
    { initialProps: { session: "room" as string | null } },
  );
  for (let i = 0; i < 20; i += 1) {
    await settle();
    await act(async () => {
      vi.advanceTimersByTime(HOST_ICE_RETRY_MS);
    });
  }
  expect(load).toHaveBeenCalledTimes(HOST_ICE_RETRIES + 1);
  rerender({ session: null });
  rerender({ session: "room" });
  await settle();
  await act(async () => {
    vi.advanceTimersByTime(HOST_ICE_RETRY_MS);
  });
  await settle();
  expect(load).toHaveBeenCalledTimes(HOST_ICE_RETRIES + 3);
});
