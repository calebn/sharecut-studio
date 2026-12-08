import { describe, expect, it, vi } from "vitest";
import { installTransportE2eHook } from "./e2eTransportHook";

describe("installTransportE2eHook", () => {
  it("lets e2e set a negative rate on the engine and removes itself", () => {
    const engine = { setPlaybackRate: vi.fn() };
    const target: Record<string, unknown> = {};
    const remove = installTransportE2eHook(engine, target);
    (
      target.__SHARECUT_E2E_TRANSPORT as { setPlaybackRate(r: number): void }
    ).setPlaybackRate(-1);
    expect(engine.setPlaybackRate).toHaveBeenCalledWith(-1);
    remove();
    expect(target.__SHARECUT_E2E_TRANSPORT).toBeUndefined();
  });

  it("does not remove a newer engine's hook", () => {
    const target: Record<string, unknown> = {};
    const removeFirst = installTransportE2eHook(
      { setPlaybackRate: vi.fn() },
      target,
    );
    installTransportE2eHook({ setPlaybackRate: vi.fn() }, target);
    removeFirst();
    expect(target.__SHARECUT_E2E_TRANSPORT).toBeDefined();
  });
});
