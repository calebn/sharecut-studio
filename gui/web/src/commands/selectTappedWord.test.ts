import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { seedScript } from "../test/scriptHostKit";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

const tap = () =>
  useDawStore.getState().setTappedWord({
    trackId: "host",
    sourceId: null,
    wordIndex: 1,
    start: 10.5,
  });
const run = () => execute("edit.selectWord", {}, { skipWhen: true });

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
});

describe("edit.selectWord", () => {
  it("selects the tapped word, wherever the playhead has gone", async () => {
    seedScript();
    tap();
    useDawStore.getState().setPlayheadSec(20);
    expect((await run()).status).toBe("ok");
    expect(useDawStore.getState().selection).toEqual({
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 1,
      endWordIndex: 1,
    });
  });

  it("refuses with no tapped word", async () => {
    seedScript();
    useDawStore.getState().setTappedWord(null);
    expect(await run()).toEqual({
      status: "disabled",
      reason: "Tap a word in the Script first",
    });
  });

  it("refuses on a link that cannot select", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "view",
      shareCapabilities: ["play", "view"],
    });
    tap();
    expect((await run()).status).toBe("disabled");
    expect(useDawStore.getState().selection).toBeNull();
  });
});
