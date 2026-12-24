import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mediaServerLine } from "../../system/joinSheetModel";
import {
  LIVE_KEYS_TEMPORARY_COPY,
  LIVE_NO_LINK_KEYS_COPY,
  LIVE_NO_LINK_KEYS_LISTENER_COPY,
  LIVE_UNSUPPORTED_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
  LIVE_UNSUPPORTED_LISTENER_COPY,
} from "../../system/roomAlertModel";

const fake = vi.hoisted(() => ({
  keys: {
    fingerprint: "F".repeat(43),
    linkSecret: new Uint8Array(32).fill(7),
    identity: null,
    persisted: true,
  },
  mode: "script" as "script" | "legacy" | "none",
  failures: 0,
}));

vi.mock("./hostRoomKeys", () => ({
  hostRoomKeys: vi.fn(async (sessionId: string) => {
    if (sessionId === "s_broken") throw new Error("no keys");
    if (fake.failures > 0) {
      fake.failures -= 1;
      throw new Error("not yet");
    }
    return fake.keys;
  }),
}));
vi.mock("./liveE2ee", () => ({ detectE2eeMode: () => fake.mode }));

import type { HostRoomKeys } from "./hostRoomKeys";
import {
  HOST_KEYS_RETRY_MS,
  hostLiveError,
  LIVE_E2EE_HOST_ERROR,
  LIVE_E2EE_ON,
  liveE2eeApplies,
  liveE2eeKey,
  MESH_E2EE_ON,
  personLiveE2ee,
  useHostLiveE2ee,
  withLiveLock,
} from "./liveSetup";

const linkKeys = {
  hostFingerprint: "H".repeat(43),
  linkSecret: new Uint8Array(32).fill(3),
};
const OFF = {
  setup: null,
  required: false,
  blocked: false,
  lock: null,
  failed: false,
};

beforeEach(() => {
  fake.mode = "script";
  fake.failures = 0;
});
afterEach(() => {
  vi.useRealTimers();
});

describe("what the live room needs for encryption (#6557)", () => {
  it("is on for every media server room, as the join sheet says", () => {
    expect(LIVE_E2EE_ON).toBe(true);
    // The Details line promises it; the two change together.
    expect(mediaServerLine("Maya")).toContain("encrypted end to end");
    expect(personLiveE2ee("s_1", "sfu", null)).toMatchObject({ blocked: true });
    expect(personLiveE2ee("s_1", "mesh", null, true, false)).toEqual(OFF);
  });

  it("is on for every browser-to-browser room too, with no fallback (#6557)", () => {
    expect(MESH_E2EE_ON).toBe(true);
    expect(personLiveE2ee("s_1", "mesh", null)).toMatchObject({
      required: true,
      blocked: true,
      lock: "no-link-keys",
    });
  });

  it("gives a person the keys from their link, through the media server only", () => {
    const state = personLiveE2ee("s_1", "sfu", linkKeys, true);
    expect(state).toMatchObject({ required: true, blocked: false, lock: null });
    expect(state.setup).toEqual({
      role: "person",
      roomId: "s_1",
      hostFingerprint: linkKeys.hostFingerprint,
      linkSecret: linkKeys.linkSecret,
    });
    expect(personLiveE2ee("s_1", "mesh", linkKeys, true, false)).toEqual(OFF);
  });

  it("applies to browser-to-browser rooms once that is on, the same way (#6557)", () => {
    expect(liveE2eeApplies("sfu", true, false)).toBe(true);
    expect(liveE2eeApplies("sfu", false, true)).toBe(false);
    expect(liveE2eeApplies("mesh", true, false)).toBe(false);
    expect(liveE2eeApplies("mesh", false, true)).toBe(true);
    const state = personLiveE2ee("s_1", "mesh", linkKeys, true, true);
    expect(state).toMatchObject({ required: true, blocked: false, lock: null });
    expect(state.setup).toEqual({
      role: "person",
      roomId: "s_1",
      hostFingerprint: linkKeys.hostFingerprint,
      linkSecret: linkKeys.linkSecret,
    });
    // No fallback: without keys, or in a browser that can't, nothing live.
    expect(personLiveE2ee("s_1", "mesh", null, true, true)).toMatchObject({
      setup: null,
      required: true,
      blocked: true,
      lock: "no-link-keys",
    });
    fake.mode = "none";
    expect(personLiveE2ee("s_1", "mesh", linkKeys, true, true)).toMatchObject({
      required: true,
      blocked: true,
      lock: "unsupported",
    });
  });

  it("gives the host its kept keys for a browser-to-browser room once that is on (#6557)", async () => {
    const { result } = renderHook(() =>
      useHostLiveE2ee("s_1", "mesh", true, true),
    );
    expect(result.current).toMatchObject({ required: true, blocked: true });
    await waitFor(() => expect(result.current.blocked).toBe(false));
    expect(result.current.setup).toEqual({
      role: "host",
      roomId: "s_1",
      keys: fake.keys,
    });
    fake.mode = "none";
    expect(
      renderHook(() => useHostLiveE2ee("s_1", "mesh", true, true)).result
        .current,
    ).toMatchObject({ required: true, blocked: true, lock: "unsupported" });
  });

  it("holds a person's live media back, saying why, when they can't take part", () => {
    expect(personLiveE2ee("s_1", "sfu", null, true)).toMatchObject({
      setup: null,
      required: true,
      blocked: true,
      lock: "no-link-keys",
    });
    expect(personLiveE2ee(null, "sfu", linkKeys, true)).toMatchObject({
      blocked: true,
      lock: null,
    });
    fake.mode = "none";
    expect(personLiveE2ee("s_1", "sfu", linkKeys, true)).toMatchObject({
      blocked: true,
      lock: "unsupported",
    });
    // A link without keys comes first: a new browser wouldn't help it.
    expect(personLiveE2ee("s_1", "sfu", null, true).lock).toBe("no-link-keys");
  });

  it("gives the host the room's kept keys, holding live media back until then", async () => {
    const { result } = renderHook(() => useHostLiveE2ee("s_1", "sfu", true));
    expect(result.current).toMatchObject({
      setup: null,
      required: true,
      blocked: true,
    });
    await waitFor(() => expect(result.current.blocked).toBe(false));
    expect(result.current.setup).toEqual({
      role: "host",
      roomId: "s_1",
      keys: fake.keys,
    });
  });

  it("never gives the host an older room's keys for a new room", async () => {
    const { result, rerender } = renderHook(
      ({ room }: { room: string }) => useHostLiveE2ee(room, "sfu", true),
      { initialProps: { room: "s_1" } },
    );
    await waitFor(() => expect(result.current.blocked).toBe(false));
    rerender({ room: "s_2" });
    expect(result.current).toMatchObject({ setup: null, blocked: true });
    await waitFor(() => expect(result.current.setup?.roomId).toBe("s_2"));
  });

  it("tells the host when the keys can't be had, and tries again by itself", async () => {
    vi.useFakeTimers();
    fake.failures = 1;
    const { result } = renderHook(() => useHostLiveE2ee("s_1", "sfu", true));
    await act(async () => {});
    expect(result.current).toMatchObject({
      setup: null,
      blocked: true,
      failed: true,
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HOST_KEYS_RETRY_MS);
    });
    expect(result.current).toMatchObject({ blocked: false, failed: false });
  });

  it("forgets a failure once the host moves to another room", async () => {
    const { result, rerender } = renderHook(
      ({ room }: { room: string }) => useHostLiveE2ee(room, "sfu", true),
      { initialProps: { room: "s_broken" } },
    );
    await waitFor(() => expect(result.current.failed).toBe(true));
    rerender({ room: "s_1" });
    expect(result.current).toMatchObject({ blocked: true, failed: false });
    await waitFor(() => expect(result.current.blocked).toBe(false));
    // Back to the first room: its old failure isn't shown before it's tried again.
    rerender({ room: "s_broken" });
    expect(result.current).toMatchObject({ blocked: true, failed: false });
  });

  it("locks the host out of an encrypted room in a browser that can't encrypt", () => {
    fake.mode = "none";
    const { result } = renderHook(() => useHostLiveE2ee("s_1", "sfu", true));
    expect(result.current).toMatchObject({
      blocked: true,
      lock: "unsupported",
    });
  });

  it("asks nothing of the host browser to browser, or while off", () => {
    expect(
      renderHook(() => useHostLiveE2ee("s_1", "mesh", true, false)).result
        .current,
    ).toEqual(OFF);
    expect(
      renderHook(() => useHostLiveE2ee("s_1", "sfu", false)).result.current,
    ).toEqual(OFF);
  });

  it("puts a guest's reason in their monitor's error, as the alert prints it", () => {
    const monitor = { error: null, hearing: false };
    expect(withLiveLock(monitor, null)).toBe(monitor);
    expect(withLiveLock(monitor, "no-link-keys").error).toBe(
      LIVE_NO_LINK_KEYS_COPY,
    );
    expect(withLiveLock(monitor, "unsupported").error).toBe(
      LIVE_UNSUPPORTED_COPY,
    );
    // A producer isn't recorded, so theirs don't say recording is fine.
    expect(withLiveLock(monitor, "no-link-keys", true).error).toBe(
      LIVE_NO_LINK_KEYS_LISTENER_COPY,
    );
    expect(withLiveLock(monitor, "unsupported", true).error).toBe(
      LIVE_UNSUPPORTED_LISTENER_COPY,
    );
    expect(LIVE_NO_LINK_KEYS_LISTENER_COPY).not.toContain("Recording");
  });

  it("gives the host's room alert the reason it can't hear, or a warning about its keys", () => {
    const host = (persisted: boolean) => ({
      setup: {
        role: "host" as const,
        roomId: "s_1",
        keys: { ...fake.keys, persisted } as unknown as HostRoomKeys,
      },
      required: true,
      blocked: false,
      lock: null,
      failed: false,
    });
    expect(hostLiveError(OFF, null)).toBeNull();
    expect(hostLiveError(OFF, "ICE failed")).toBe("ICE failed");
    expect(
      hostLiveError(
        { ...OFF, required: true, blocked: true, lock: "unsupported" },
        null,
      ),
    ).toBe(LIVE_UNSUPPORTED_HOST_COPY);
    expect(
      hostLiveError(
        { ...OFF, required: true, blocked: true, failed: true },
        null,
      ),
    ).toBe(LIVE_E2EE_HOST_ERROR);
    expect(hostLiveError(host(true), null)).toBeNull();
    expect(hostLiveError(host(false), null)).toBe(LIVE_KEYS_TEMPORARY_COPY);
    // The monitor's own failure comes before the warning.
    expect(hostLiveError(host(false), "ICE failed")).toBe("ICE failed");
  });

  it("tells a host whose app or browser can't encrypt where it can hear the room (#6557)", () => {
    // Studio is served on this computer; a current browser opens it, with keys of its own.
    expect(LIVE_UNSUPPORTED_HOST_COPY).toBe(
      "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine. To hear it, open ShareCut Studio in a current Chrome, Edge, Firefox or Safari on this computer, send everyone's link again from Invite there, and record from there.",
    );
  });

  it("names each setup so a new one starts the room again", () => {
    expect(liveE2eeKey(null)).toBe("");
    const person = personLiveE2ee("s_1", "sfu", linkKeys, true).setup;
    expect(liveE2eeKey(person)).toBe(`person:s_1:${linkKeys.hostFingerprint}`);
  });
});
