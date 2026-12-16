// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useSystemShareUrl } from "../hooks/useSystemShareUrl";
import { PRIMARY_COARSE_QUERY } from "./shareOrSave";
import { hasSystemShareUrl, shareUrlWithSheet } from "./shareUrl";

function mockCoarseMedia(initial: boolean) {
  let matches = initial;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === PRIMARY_COARSE_QUERY ? matches : false,
    media: query,
    onchange: null,
    addEventListener: (_event: string, listener: () => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_event: string, listener: () => void) => {
      listeners.delete(listener);
    },
    dispatchEvent: () => true,
  }));
  return {
    setCoarse(next: boolean) {
      matches = next;
      for (const listener of listeners) listener();
    },
  };
}

describe("hasSystemShareUrl and useSystemShareUrl", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("requires both navigator.share and a coarse primary pointer", () => {
    mockCoarseMedia(true);
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: vi.fn(),
    });
    expect(hasSystemShareUrl()).toBe(true);

    mockCoarseMedia(false);
    expect(hasSystemShareUrl()).toBe(false);

    mockCoarseMedia(true);
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: undefined,
    });
    expect(hasSystemShareUrl()).toBe(false);
  });

  it("updates live when the primary pointer changes", () => {
    const media = mockCoarseMedia(true);
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: vi.fn(),
    });
    const { result } = renderHook(() => useSystemShareUrl());
    expect(result.current).toBe(true);

    act(() => media.setCoarse(false));
    expect(result.current).toBe(false);

    act(() => media.setCoarse(true));
    expect(result.current).toBe(true);
  });
});

describe("shareUrlWithSheet", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shares the URL when navigator.share resolves", async () => {
    const share = vi.fn().mockResolvedValue(undefined);
    const canShare = vi.fn().mockReturnValue(true);
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: share,
    });
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: canShare,
    });

    await expect(shareUrlWithSheet("https://example.test/r/1")).resolves.toBe(
      "shared",
    );
    expect(canShare).toHaveBeenCalledWith({ url: "https://example.test/r/1" });
    expect(share).toHaveBeenCalledWith({ url: "https://example.test/r/1" });
  });

  it("returns cancelled on AbortError without falling back", async () => {
    const share = vi
      .fn()
      .mockRejectedValue(new DOMException("dismissed", "AbortError"));
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: share,
    });
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: undefined,
    });

    await expect(shareUrlWithSheet("https://example.test/r/1")).resolves.toBe(
      "cancelled",
    );
  });

  it("falls back when navigator.share rejects with NotAllowedError or canShare is false", async () => {
    const share = vi
      .fn()
      .mockRejectedValue(new DOMException("gesture lost", "NotAllowedError"));
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: share,
    });
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: () => true,
    });
    await expect(shareUrlWithSheet("https://example.test/r/1")).resolves.toBe(
      "fallback",
    );

    const unshared = vi.fn();
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: unshared,
    });
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: () => false,
    });
    await expect(shareUrlWithSheet("https://example.test/r/1")).resolves.toBe(
      "fallback",
    );
    expect(unshared).not.toHaveBeenCalled();
  });
});
