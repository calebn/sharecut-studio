import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { setChrome } from "../test/chrome";
import { minimalProject } from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

describe("segment.library", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({ project: null, projectPath: "", guestMode: null });
    setChrome({ segmentLibraryOpen: false, settingsSheetOpen: false });
  });

  afterEach(() => clearRegisteredCommands());

  it("opens the existing sheet on Home", async () => {
    expect(await execute("segment.library")).toEqual({ status: "ok" });
    expect(useDawStore.getState().chrome.segmentLibraryOpen).toBe(true);
  });

  it("opens the same sheet in a project and closes Settings first", async () => {
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    setChrome({ settingsSheetOpen: true });
    expect(await execute("segment.library")).toEqual({ status: "ok" });
    expect(useDawStore.getState().chrome.settingsSheetOpen).toBe(false);
    expect(useDawStore.getState().chrome.segmentLibraryOpen).toBe(true);
  });

  it("does not open from a share link, even on the existing pointer path", async () => {
    useDawStore.setState({ projectPath: "share:tok" });
    expect(await execute("segment.library")).toMatchObject({
      status: "disabled",
    });
    expect(await execute("segment.library", {}, { skipWhen: true })).toEqual({
      status: "disabled",
      reason: "Segment library is host-only",
    });
    expect(useDawStore.getState().chrome.segmentLibraryOpen).toBe(false);
  });
});
