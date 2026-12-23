import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { setChrome } from "../test/chrome";
import { minimalProject } from "../test/fixtures";
import { buildCommandContext } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import { registerTranscriptViewCommands, registerViewCommands } from "./view";

const run = (id: "view.toggleScript" | "transcript.findReplace") =>
  execute(id, {}, { skipWhen: true });

describe("while a short screen's lanes take the Script's room", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerViewCommands();
    registerTranscriptViewCommands();
    useDawStore.getState().hydrate("/tmp/ep", minimalProject());
    setChrome({ transcriptFindReplaceOpen: false });
    useDawStore.setState({
      stage: "edit",
      scriptCollapsed: false,
      scriptFocus: false,
      scriptYields: true,
    });
  });

  it("the Script toggle opens and closes Script focus, storing nothing", async () => {
    expect(buildCommandContext().transcriptFocused).toBe(false);
    await run("view.toggleScript");
    expect(useDawStore.getState()).toMatchObject({
      scriptFocus: true,
      scriptCollapsed: false,
    });
    expect(buildCommandContext().transcriptFocused).toBe(true);
    await run("view.toggleScript");
    expect(useDawStore.getState()).toMatchObject({
      scriptFocus: false,
      scriptCollapsed: false,
    });
  });

  it("the Script toggle closes Script focus after the lanes give the room back", async () => {
    useDawStore.setState({ scriptFocus: true, scriptYields: false });
    await run("view.toggleScript");
    expect(useDawStore.getState()).toMatchObject({
      scriptFocus: false,
      scriptCollapsed: false,
    });
  });

  it("Find opens in Script focus, even when it was already on", async () => {
    setChrome({ transcriptFindReplaceOpen: true });
    await run("transcript.findReplace");
    expect(useDawStore.getState()).toMatchObject({
      scriptFocus: true,
      chrome: { transcriptFindReplaceOpen: true },
    });
  });

  it("never enters Script focus when the lanes shrink under an open Find", () => {
    useDawStore.setState({ scriptYields: false });
    setChrome({ transcriptFindReplaceOpen: true });
    useDawStore.getState().setScriptYields(true);
    expect(useDawStore.getState().scriptFocus).toBe(false);
  });

  it("Find from another stage asks the Script to show, until that stage is left", async () => {
    useDawStore.setState({ stage: "review", scriptYields: false });
    await run("transcript.findReplace");
    expect(useDawStore.getState()).toMatchObject({
      pendingScriptShow: true,
      scriptFocus: false,
    });
    useDawStore.getState().openStage("review");
    expect(useDawStore.getState().pendingScriptShow).toBe(false);
  });
});
