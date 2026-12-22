import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { PipelineWorkingSet } from "../../hooks/usePipelineWorkingSet";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import { useCleanup } from "./useCleanup";

function workingSet(
  config: Record<string, unknown> | null,
  loadError: string | null = null,
) {
  const update = vi.fn(async () => true);
  const set = {
    cfg: config ? pipelineConfig({ config }) : null,
    loadError,
    update,
  } as unknown as PipelineWorkingSet;
  return { set, update };
}

const recipeOf = (update: ReturnType<typeof vi.fn>) =>
  (
    update.mock.calls[0] as unknown as [
      (c: { config: Record<string, unknown> }) => unknown,
    ]
  )[0];

describe("useCleanup", () => {
  it("shows the project's tighten and loudness choice", () => {
    const { set } = workingSet({
      tighten: { intensity: "aggressive" },
      master: { integrated_lufs: -14 },
    });
    const { result } = renderHook(() => useCleanup(set));
    expect(result.current.cleanup).toEqual({
      tight: "tight",
      loudness: "streaming",
    });
  });

  it("saves a choice into the project's pipeline settings", () => {
    const { set, update } = workingSet({ tighten: { intensity: "medium" } });
    const { result } = renderHook(() => useCleanup(set));
    result.current.onCleanup({ tight: "tight", loudness: "broadcast" });
    expect(update).toHaveBeenCalledOnce();
    expect(
      recipeOf(update)({ config: { tighten: { intensity: "medium" } } }),
    ).toEqual({
      config: {
        tighten: { intensity: "aggressive" },
        master: { integrated_lufs: -23 },
      },
    });
  });

  it("changes only the picked setting, against the settings read at save time", () => {
    const { set, update } = workingSet({ tighten: { intensity: "medium" } });
    const { result } = renderHook(() => useCleanup(set));
    result.current.onCleanup({ loudness: "broadcast" });
    const saved = {
      tighten: { intensity: "light" },
      master: { integrated_lufs: -14 },
    };
    expect(recipeOf(update)({ config: saved })).toEqual({
      config: {
        tighten: { intensity: "light" },
        master: { integrated_lufs: -23 },
      },
    });
  });

  it("shows no choice while the settings load, and says why", () => {
    const loading = renderHook(() => useCleanup(workingSet(null).set));
    expect(loading.result.current.cleanup).toBeNull();
    expect(loading.result.current.cleanupDisabledReason).toBe(
      "Loading saved settings",
    );
    const failed = renderHook(() =>
      useCleanup(workingSet(null, "Network error").set),
    );
    expect(failed.result.current.cleanupDisabledReason).toBe(
      "Open Advanced to try loading saved settings again",
    );
  });
});
