import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  type LiveSyncInputs,
  noteGuestManifestUpdating,
  noteGuestWsState,
  resetLiveReviewSync,
  resolveLiveSyncStatus,
  useLiveReviewSync,
} from "./liveReviewSync";

function baseInputs(overrides: Partial<LiveSyncInputs> = {}): LiveSyncInputs {
  return {
    guest: true,
    frozenReview: false,
    hasProject: true,
    guestActive: true,
    readsSavedCopy: false,
    hostCause: null,
    sync: {
      token: "tok",
      wsConnected: true,
      manifestUpdating: false,
      deviceOffline: false,
    },
    guestRebuilding: false,
    mixBehind: false,
    hasAudioError: false,
    frameRecovery: false,
    ...overrides,
  };
}

afterEach(() => {
  resetLiveReviewSync();
  vi.restoreAllMocks();
});

describe("resolveLiveSyncStatus", () => {
  it("returns undefined for hosts, pinned/frozen links, and unloaded projects", () => {
    expect(resolveLiveSyncStatus(baseInputs({ guest: false }))).toBeUndefined();
    expect(
      resolveLiveSyncStatus(baseInputs({ frozenReview: true })),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(baseInputs({ hasProject: false })),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(
        baseInputs({ guestActive: false, readsSavedCopy: false }),
      ),
    ).toBeUndefined();
  });

  it("reports synced, updating, and offline in priority order for unpinned live guests", () => {
    expect(resolveLiveSyncStatus(baseInputs())).toBe("synced");
    expect(resolveLiveSyncStatus(baseInputs({ guestRebuilding: true }))).toBe(
      "updating",
    );
    expect(
      resolveLiveSyncStatus(
        baseInputs({
          sync: {
            token: "tok",
            wsConnected: true,
            manifestUpdating: true,
            deviceOffline: false,
          },
        }),
      ),
    ).toBe("updating");

    // Offline wins over updating and mixBehind.
    expect(
      resolveLiveSyncStatus(
        baseInputs({ hostCause: "host", guestRebuilding: true }),
      ),
    ).toBe("offline");
    expect(
      resolveLiveSyncStatus(
        baseInputs({ readsSavedCopy: true, guestActive: false }),
      ),
    ).toBe("offline");
    expect(
      resolveLiveSyncStatus(
        baseInputs({
          sync: {
            token: "tok",
            wsConnected: false,
            manifestUpdating: true,
            deviceOffline: false,
          },
        }),
      ),
    ).toBe("offline");
    expect(
      resolveLiveSyncStatus(
        baseInputs({
          sync: {
            token: "tok",
            wsConnected: true,
            manifestUpdating: false,
            deviceOffline: true,
          },
        }),
      ),
    ).toBe("offline");

    // Suppresses synced when mixBehind is shown, and suppresses all pills (including
    // offline and updating) when an active audio error or frame recovery alert is shown.
    expect(
      resolveLiveSyncStatus(baseInputs({ mixBehind: true })),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(baseInputs({ hasAudioError: true })),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(
        baseInputs({ hasAudioError: true, readsSavedCopy: true }),
      ),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(
        baseInputs({
          hasAudioError: true,
          hostCause: "host",
          sync: {
            token: "tok",
            wsConnected: false,
            manifestUpdating: true,
            deviceOffline: true,
          },
        }),
      ),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(
        baseInputs({ frameRecovery: true, readsSavedCopy: true }),
      ),
    ).toBeUndefined();
    expect(
      resolveLiveSyncStatus(
        baseInputs({ frameRecovery: true, guestRebuilding: true }),
      ),
    ).toBeUndefined();
  });
});

describe("useLiveReviewSync", () => {
  it("tracks wsConnected, manifestUpdating, and browser offline events scoped by token", () => {
    const { result } = renderHook(() => useLiveReviewSync("tok-a"));
    expect(result.current.wsConnected).toBeNull();
    expect(result.current.manifestUpdating).toBe(false);

    act(() => noteGuestWsState("tok-a", true));
    expect(result.current.wsConnected).toBe(true);

    act(() => noteGuestManifestUpdating("tok-a", true));
    expect(result.current.manifestUpdating).toBe(true);

    act(() => noteGuestWsState("tok-a", false));
    expect(result.current.wsConnected).toBe(false);

    // Other tokens do not bleed into tok-a's wsConnected state.
    act(() => noteGuestWsState("tok-b", true));
    expect(result.current.wsConnected).toBeNull();
    expect(result.current.manifestUpdating).toBe(false);

    const onLineSpy = vi.spyOn(navigator, "onLine", "get");
    onLineSpy.mockReturnValue(false);
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    expect(result.current.deviceOffline).toBe(true);

    onLineSpy.mockReturnValue(true);
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(result.current.deviceOffline).toBe(false);
  });
});
