import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { ariaKeyShortcutsFor, keymapCommandById } from "../../keymap/registry";
import { reviewHear } from "../../review/reviewHear";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import { STAGE_IDS, type StageId } from "../../types/stage";
import { usePlayerProps } from "./usePlayerProps";

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate("/tmp/player-ab/episode.sharecut", minimalProject());
  useDawStore.setState({ guestMode: null, selection: null });
  reviewHear.clear();
});

const keysOn = (stage: StageId, form: "bar" | "expanded" = "bar") => {
  useDawStore.setState({ stage });
  return renderHook(() => usePlayerProps(form, () => undefined)).result.current
    .abKeys;
};

describe("the Player's A and B key hints per stage", () => {
  it("advertises A alone on Edit, from the registry binding that holds the original", () => {
    expect(keymapCommandById("transport.hearOriginal")?.when).toBe("editStage");
    expect(keysOn("edit")).toEqual({
      a: ariaKeyShortcutsFor("transport.hearOriginal"),
    });
    expect(keysOn("edit")?.a).toBe("A");
    expect(keysOn("edit")?.b).toBeUndefined();
  });

  it("advertises nothing on Edit while a suggestion is selected, where A plays the suggestion", () => {
    useDawStore.setState({
      selection: { kind: "pending", id: "p1", trackId: "t1" },
    });
    expect(keysOn("edit")).toBeUndefined();
  });

  it("advertises A and B on Review only while the stage can hear a side", () => {
    expect(keysOn("review")).toBeUndefined();
    reviewHear.publish({ canHear: false, hear: () => undefined });
    expect(keysOn("review")).toBeUndefined();
    reviewHear.publish({ canHear: true, hear: () => undefined });
    expect(keysOn("review")).toEqual({ a: "A", b: "B" });
  });

  it.each(STAGE_IDS.filter((stage) => stage !== "edit" && stage !== "review"))(
    "advertises no key on %s, where neither is bound",
    (stage) => {
      expect(keysOn(stage)).toBeUndefined();
    },
  );

  it("gives the expanded Player the same hints as the bar", () => {
    reviewHear.publish({ canHear: true, hear: () => undefined });
    expect(keysOn("review", "expanded")).toEqual(keysOn("review", "bar"));
    expect(keysOn("review", "expanded")).toEqual({ a: "A", b: "B" });
  });
});

describe("the registry note for the Original button", () => {
  it("says what A does on Edit and does not claim Edited is B", () => {
    const note = keymapCommandById("transport.hearOriginal")?.notes ?? "";
    expect(note).toContain("hold to hear the original");
    expect(note).toContain("Original button");
    expect(note).not.toContain("Edited is B");
  });
});
