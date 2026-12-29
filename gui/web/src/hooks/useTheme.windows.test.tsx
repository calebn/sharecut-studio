import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import {
  __resetThemeForTests,
  initTheme,
  THEME_STORAGE_KEY,
  useTheme,
} from "./useTheme";

it("takes up a theme chosen in another window", () => {
  localStorage.setItem(THEME_STORAGE_KEY, "dark");
  __resetThemeForTests();
  initTheme();
  const { result } = renderHook(() => useTheme());
  act(() => {
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: THEME_STORAGE_KEY,
        newValue: "light",
        storageArea: localStorage,
      }),
    );
  });
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(result.current.preference).toBe("light");
});
