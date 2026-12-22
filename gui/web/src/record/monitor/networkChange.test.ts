import { afterEach, describe, expect, it, vi } from "vitest";
import { watchNetworkChange } from "./networkChange";

describe("watchNetworkChange", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reports online and connection changes until unwatched", () => {
    const connection = new EventTarget();
    vi.stubGlobal("navigator", { connection });
    const onChange = vi.fn();
    const unwatch = watchNetworkChange(onChange);
    window.dispatchEvent(new Event("online"));
    connection.dispatchEvent(new Event("change"));
    expect(onChange).toHaveBeenCalledTimes(2);
    unwatch();
    window.dispatchEvent(new Event("online"));
    connection.dispatchEvent(new Event("change"));
    expect(onChange).toHaveBeenCalledTimes(2);
  });
});
