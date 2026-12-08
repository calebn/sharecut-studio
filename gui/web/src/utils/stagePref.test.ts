import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { shareProjectKey } from "../shareMode";
import {
  readDeliverOutput,
  readLastStage,
  writeDeliverOutput,
  writeLastStage,
} from "./stagePref";

const PATH = "/tmp/ep.project.json";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("the Deliver output memory", () => {
  it("keeps the open output per project", () => {
    writeDeliverOutput(PATH, "chapters");
    expect(localStorage.getItem(`sharecut.deliverOutput:${PATH}`)).toBe(
      "chapters",
    );
    expect(readDeliverOutput(PATH)).toBe("chapters");
    expect(readDeliverOutput("/tmp/other.json")).toBeNull();
    writeDeliverOutput(PATH, "clips");
    expect(readDeliverOutput(PATH)).toBe("clips");
  });

  it("ignores a stored value that is not an output", () => {
    localStorage.setItem(`sharecut.deliverOutput:${PATH}`, "transcript");
    expect(readDeliverOutput(PATH)).toBeNull();
  });

  it("never writes or reads a key for a share link or no project", () => {
    const share = shareProjectKey("SECRETTOKEN");
    writeDeliverOutput(share, "feed");
    writeDeliverOutput("", "feed");
    expect(localStorage.length).toBe(0);
    localStorage.setItem(`sharecut.deliverOutput:${share}`, "feed");
    expect(readDeliverOutput(share)).toBeNull();
  });

  it("does not throw when storage is blocked", () => {
    const blocked = () => {
      throw new DOMException("blocked", "SecurityError");
    };
    vi.stubGlobal("localStorage", { getItem: blocked, setItem: blocked });
    expect(() => writeDeliverOutput(PATH, "feed")).not.toThrow();
    expect(readDeliverOutput(PATH)).toBeNull();
  });

  it("leaves the last stage key as it was", () => {
    writeLastStage(PATH, "deliver");
    writeDeliverOutput(PATH, "listen");
    expect(localStorage.getItem(`sharecut.lastStage:${PATH}`)).toBe("deliver");
    expect(readLastStage(PATH)).toBe("deliver");
    writeLastStage(shareProjectKey("SECRETTOKEN"), "deliver");
    expect(localStorage.length).toBe(2);
  });
});
