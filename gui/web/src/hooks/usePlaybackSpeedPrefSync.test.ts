import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it } from "vitest";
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

afterEach(() => localStorage.clear());

it("takes up a speed chosen in another tab before it mounted", () => {
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
  const { unmount } = renderHook(() => usePlaybackSpeedPrefSync());
  const s = useDawStore.getState();
  expect([s.chosenPlaybackRate, s.playbackRate]).toEqual([1.5, 1.5]);
  unmount();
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
