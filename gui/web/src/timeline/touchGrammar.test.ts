import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { announceArmed } from "./touchGrammar";

describe("announceArmed", () => {
  beforeEach(() => {
    useDawStore.setState({ feedbackToast: null, statusAnnouncement: "" });
  });

  it("shows a toast for a held target", () => {
    announceArmed({ kind: "trim-out", id: "c", axis: "x", quiet: false });
    const state = useDawStore.getState();
    expect(state.feedbackToast?.message).toContain("Trim end armed");
    expect(state.statusAnnouncement).toContain("Trim end armed");
  });

  it("only speaks for a quick drag, with nothing on screen", () => {
    announceArmed({ kind: "trim-out", id: "c", axis: "x", quiet: true });
    const state = useDawStore.getState();
    expect(state.feedbackToast).toBeNull();
    expect(state.statusAnnouncement).toContain("Trim end armed");
  });
});
