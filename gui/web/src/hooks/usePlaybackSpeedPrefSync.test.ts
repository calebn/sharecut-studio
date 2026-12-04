import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import {
  PLAYBACK_SPEED_STORAGE_KEY,
  resetPlaybackSpeedPrefStateForTests,
} from "../utils/playbackSpeedPref";
import { usePlaybackSpeedPrefSync } from "./usePlaybackSpeedPrefSync";

beforeEach(() => {
  resetPlaybackSpeedPrefStateForTests();
  localStorage.clear();
  useDawStore.setState({
    chosenPlaybackRate: 1,
    playbackRate: 1,
    followingClientId: null,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  resetPlaybackSpeedPrefStateForTests();
  localStorage.clear();
});

it("takes up a speed chosen in another tab before it mounted", () => {
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
  const { unmount } = renderHook(() => usePlaybackSpeedPrefSync());
  const s = useDawStore.getState();
  expect([s.chosenPlaybackRate, s.playbackRate]).toEqual([1.5, 1.5]);
  unmount();
});

it("adopts 1x on remount when another tab cleared storage while unmounted", () => {
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
  const first = renderHook(() => usePlaybackSpeedPrefSync());
  expect([
    useDawStore.getState().chosenPlaybackRate,
    useDawStore.getState().playbackRate,
  ]).toEqual([1.5, 1.5]);
  first.unmount();

  localStorage.removeItem(PLAYBACK_SPEED_STORAGE_KEY);
  const again = renderHook(() => usePlaybackSpeedPrefSync());
  expect([
    useDawStore.getState().chosenPlaybackRate,
    useDawStore.getState().playbackRate,
  ]).toEqual([1, 1]);
  again.unmount();

  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "2");
  const third = renderHook(() => usePlaybackSpeedPrefSync());
  expect(useDawStore.getState().chosenPlaybackRate).toBe(2);
  third.unmount();

  localStorage.clear();
  const fourth = renderHook(() => usePlaybackSpeedPrefSync());
  expect([
    useDawStore.getState().chosenPlaybackRate,
    useDawStore.getState().playbackRate,
  ]).toEqual([1, 1]);
  fourth.unmount();
});

it("keeps an unpersisted local choice on remount when storage is empty or holds an older value", () => {
  const setItemSpy = vi
    .spyOn(Storage.prototype, "setItem")
    .mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });

  const first = renderHook(() => usePlaybackSpeedPrefSync());
  useDawStore.getState().setPlaybackSpeed(2);
  first.unmount();
  const second = renderHook(() => usePlaybackSpeedPrefSync());
  expect(useDawStore.getState().chosenPlaybackRate).toBe(2);
  second.unmount();

  setItemSpy.mockRestore();
  resetPlaybackSpeedPrefStateForTests();
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.25");
  useDawStore.setState({ chosenPlaybackRate: 1.25, playbackRate: 1.25 });
  const thirdSetItemSpy = vi
    .spyOn(Storage.prototype, "setItem")
    .mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });

  const third = renderHook(() => usePlaybackSpeedPrefSync());
  useDawStore.getState().setPlaybackSpeed(2);
  third.unmount();
  const fourth = renderHook(() => usePlaybackSpeedPrefSync());
  expect(useDawStore.getState().chosenPlaybackRate).toBe(2);
  fourth.unmount();

  thirdSetItemSpy.mockRestore();
  localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
  const fifth = renderHook(() => usePlaybackSpeedPrefSync());
  expect([
    useDawStore.getState().chosenPlaybackRate,
    useDawStore.getState().playbackRate,
  ]).toEqual([1.5, 1.5]);
  fifth.unmount();
});

it("keeps the in-memory choice on mount when storage reads are blocked", () => {
  useDawStore.setState({ chosenPlaybackRate: 1.5, playbackRate: 1.5 });
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  const { unmount } = renderHook(() => usePlaybackSpeedPrefSync());
  expect([
    useDawStore.getState().chosenPlaybackRate,
    useDawStore.getState().playbackRate,
  ]).toEqual([1.5, 1.5]);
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
