import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { PLAYBACK_SPEED_STORAGE_KEY } from "../utils/playbackSpeedPref";
import { usePlaybackSpeedPrefSync } from "./usePlaybackSpeedPrefSync";

beforeEach(() => {
  localStorage.clear();
  useDawStore.setState({
    chosenPlaybackRate: 1,
    playbackRate: 1,
    followingClientId: null,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

it("takes up a speed chosen in another tab before it mounted", () => {
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
  const { unmount } = renderHook(() => usePlaybackSpeedPrefSync());
  const s = useDawStore.getState();
  expect([s.chosenPlaybackRate, s.playbackRate]).toEqual([1.5, 1.5]);
  unmount();
});

it("keeps a speed this tab could not store when it mounts again", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("full", "QuotaExceededError");
  });
  const first = renderHook(() => usePlaybackSpeedPrefSync());
  useDawStore.getState().setPlaybackSpeed(1.5);
  first.unmount();
  const again = renderHook(() => usePlaybackSpeedPrefSync());
  expect(useDawStore.getState().chosenPlaybackRate).toBe(1.5);
  again.unmount();
});

it("ignores a change to another storage area", () => {
  const { unmount } = renderHook(() => usePlaybackSpeedPrefSync());
  window.dispatchEvent(
    new StorageEvent("storage", {
      key: null,
      newValue: null,
      storageArea: window.sessionStorage,
    }),
  );
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "2");
  window.dispatchEvent(
    new StorageEvent("storage", {
      key: PLAYBACK_SPEED_STORAGE_KEY,
      newValue: "2",
      storageArea: window.sessionStorage,
    }),
  );
  expect(useDawStore.getState().chosenPlaybackRate).toBe(1);
  window.dispatchEvent(
    new StorageEvent("storage", {
      key: PLAYBACK_SPEED_STORAGE_KEY,
      newValue: "2",
      storageArea: window.localStorage,
    }),
  );
  expect(useDawStore.getState().chosenPlaybackRate).toBe(2);
  unmount();
});
