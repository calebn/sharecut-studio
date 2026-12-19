import { afterEach, describe, expect, it, vi } from "vitest";
import {
  notifyWordListChanged,
  onWordListChanged,
  resetWordListChangedForTests,
  type WordListChange,
} from "./wordListChanged";

const ENTRY = {
  id: "e1",
  match: "wazoo",
  replace: "Wazzu",
  match_type: "word" as const,
  scope: "episode" as const,
  added_at: "2026-01-01T00:00:00Z",
};

afterEach(() => resetWordListChangedForTests());

describe("word list change emitter", () => {
  it("delivers a change to a subscriber and stops after unsubscribe", () => {
    const seen: WordListChange[] = [];
    const stop = onWordListChanged("/ep", (change) => seen.push(change));
    notifyWordListChanged("/ep", { kind: "added", entry: ENTRY });
    notifyWordListChanged("/ep", { kind: "removed", id: "e1" });
    stop();
    notifyWordListChanged("/ep", { kind: "removed", id: "e2" });
    expect(seen).toEqual([
      { kind: "added", entry: ENTRY },
      { kind: "removed", id: "e1" },
    ]);
  });

  it("keeps projects apart", () => {
    const one = vi.fn();
    const two = vi.fn();
    onWordListChanged("/one", one);
    onWordListChanged("/two", two);
    notifyWordListChanged("/one", { kind: "removed", id: "x" });
    expect(one).toHaveBeenCalledTimes(1);
    expect(two).not.toHaveBeenCalled();
  });

  it("lets every listener run when one throws", () => {
    const after = vi.fn();
    onWordListChanged("/ep", () => {
      throw new Error("boom");
    });
    onWordListChanged("/ep", after);
    expect(() =>
      notifyWordListChanged("/ep", { kind: "removed", id: "x" }),
    ).not.toThrow();
    expect(after).toHaveBeenCalledTimes(1);
  });

  it("does nothing for a project nobody listens to", () => {
    expect(() =>
      notifyWordListChanged("/none", { kind: "removed", id: "x" }),
    ).not.toThrow();
  });
});
