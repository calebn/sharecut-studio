import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import type { HearMode } from "../../system/Player";
import { minimalProject } from "../../test/fixtures";
import { chooseAuditionSide } from "./auditionSide";
import { usePlayerProps } from "./usePlayerProps";

const s = () => useDawStore.getState();

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  s().hydrate("/tmp/player-props/hear.sharecut", minimalProject());
  useDawStore.setState({
    guestMode: null,
    auditionMode: "mix",
    statusAnnouncement: "",
    feedbackToast: null,
  });
});

async function pick(mode: HearMode) {
  const { result } = renderHook(() => usePlayerProps("bar", () => undefined));
  await act(async () => result.current.hearMenu?.onMode(mode));
}

describe("usePlayerProps Hear menu", () => {
  it.each([
    ["edited", "Hearing: Without mix processing."],
    ["original", "Hearing: Original."],
  ] as const)("says %s was picked, without a toast", async (mode, said) => {
    await pick(mode);
    expect(s().statusAnnouncement).toBe(said);
    expect(s().feedbackToast).toBeNull();
  });

  it("says Full mix on the way back", async () => {
    useDawStore.setState({ auditionMode: "raw" });
    await pick("mix");
    expect(s().statusAnnouncement).toBe("Hearing: Full mix.");
  });

  it("says nothing when the picked mode is already playing", async () => {
    await pick("mix");
    expect(s().statusAnnouncement).toBe("");
  });

  it("says nothing on an A/B press", async () => {
    await act(async () => chooseAuditionSide("A"));
    expect(s().auditionMode).toBe("raw");
    expect(s().statusAnnouncement).toBe("");
  });
});
