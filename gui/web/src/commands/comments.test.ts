import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { noComposer } from "../test/composerStore";
import { minimalProject } from "../test/fixtures";
import { HISTORY_ROOT_ID } from "../types/project";
import { registerEditComposer } from "./editComposerMount";
import { clearRegisteredCommands } from "./execute";
import { executePointerCommand } from "./pointer";
import { registerDawCommands } from "./register";

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate(
      "share:tok",
      minimalProject({ timeline_duration_sec: 600 }),
      "comment",
      ["view", "comment"],
    );
  useDawStore.setState({
    stage: "review",
    ...noComposer,
    isPlaying: false,
    playStartSec: null,
  });
});

describe("comment.draftAt pauses the episode it opens a comment on in the phone Listen layout", () => {
  beforeEach(() => {
    useDawStore.setState({ shellBreakpoint: "phone", guestMode: "comment" });
  });

  it("pauses playback and promises to play it on", async () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().commentDraft).toEqual({
      startSec: 86,
      endSec: null,
      headId: HISTORY_ROOT_ID,
    });
    expect(useDawStore.getState().composer.draft?.resume).toBe(true);
  });

  it("leaves a paused transport alone and promises nothing", async () => {
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().composer.draft?.resume).toBe(false);
  });

  it("leaves a playing transport alone on a desktop", async () => {
    useDawStore.setState({
      shellBreakpoint: "desktop",
      isPlaying: true,
      playStartSec: 0,
    });
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().composer.draft?.resume).toBe(false);
  });

  it("pauses without an atTime too, as the selection bar does", async () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    await executePointerCommand("comment.draftAt", {});
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().composer.draft?.resume).toBe(true);
  });
});

describe("comment.draftAt on a handheld phone held sideways", () => {
  beforeEach(() => {
    useDawStore.setState({
      shellBreakpoint: "tablet",
      handheldLandscape: true,
      guestMode: "comment",
    });
  });

  it("pauses playback and promises to play it on, as in portrait", async () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().composer.draft?.resume).toBe(true);
  });

  it("leaves playback alone for an Editor", async () => {
    useDawStore.setState({
      guestMode: "edit",
      isPlaying: true,
      playStartSec: 0,
    });
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("leaves playback alone on a tablet that is not handheld", async () => {
    useDawStore.setState({
      handheldLandscape: false,
      isPlaying: true,
      playStartSec: 0,
    });
    await executePointerCommand("comment.draftAt", { atTime: 86 });
    expect(useDawStore.getState().isPlaying).toBe(true);
  });
});

describe("comment.draftAt on a selection whose words are refreshing", () => {
  it("is refused with the reason and opens no draft", async () => {
    useDawStore.getState().hydrate(
      "share:tok",
      minimalProject({
        timeline_duration_sec: 600,
        transcript: {
          utterances: [
            {
              track_id: "speaker",
              speaker: "Speaker",
              start: 1,
              end: 7,
              text: "one two",
            },
          ],
        },
        meta: {
          name: "t",
          workspace_dir: "/tmp",
          hydration: { transcript_words: false },
        },
      }),
      "comment",
      ["view", "comment"],
    );
    useDawStore.setState({
      stage: "review",
      playheadSec: 90,
      selection: {
        kind: "transcriptRange",
        trackId: "speaker",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 1,
      },
    });
    const result = await executePointerCommand("comment.draftAt", {});
    expect(result).toMatchObject({
      status: "disabled",
      reason: "Refreshing the transcript. Try again in a moment.",
    });
    expect(useDawStore.getState().commentDraft).toBeNull();
  });
});

describe("comment.draftAt on Edit", () => {
  let unmount: () => void;
  beforeEach(() => {
    useDawStore.setState({ stage: "edit", shellBreakpoint: "desktop" });
    unmount = registerEditComposer();
  });
  afterEach(() => unmount());

  it("opens the Review queue when no Edit composer is mounted", async () => {
    unmount();
    await executePointerCommand("comment.draftAt", { atTime: 12 });
    const state = useDawStore.getState();
    expect(state.stage).toBe("review");
    expect(state.commentDraft?.startSec).toBe(12);
    unmount = registerEditComposer();
  });

  it.each([
    ["atTime and keepPin", { atTime: 12, keepPin: true }],
    ["atTime", { atTime: 12 }],
  ])("stays on Edit with the composer open, %s", async (_name, args) => {
    await executePointerCommand("comment.draftAt", args);
    const state = useDawStore.getState();
    expect(state.stage).toBe("edit");
    expect(state.composer.surface).toBe("composer");
    expect(state.commentDraft?.startSec).toBe(12);
  });

  it("stays on Edit with no args, anchored at the playhead", async () => {
    useDawStore.setState({ playheadSec: 33 });
    await executePointerCommand("comment.draftAt", {});
    const state = useDawStore.getState();
    expect(state.stage).toBe("edit");
    expect(state.composer.surface).toBe("composer");
    expect(state.commentDraft?.startSec).toBe(33);
  });

  it("stays on Edit for an Editor link", async () => {
    useDawStore.setState({ guestMode: "edit" });
    await executePointerCommand("comment.draftAt", { atTime: 12 });
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().composer.surface).toBe("composer");
  });

  it("stays on Edit when the phone layout is used", async () => {
    useDawStore.setState({ shellBreakpoint: "phone" });
    await executePointerCommand("comment.draftAt", { atTime: 12 });
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().composer.surface).toBe("composer");
  });
});

describe("comment.draftAt off Edit", () => {
  it.each(["review", "prepare", "deliver", "record"] as const)(
    "opens the Review queue from %s as before",
    async (stage) => {
      useDawStore.setState({ stage, shellBreakpoint: "desktop" });
      await executePointerCommand("comment.draftAt", { atTime: 12 });
      const state = useDawStore.getState();
      expect(state.stage).toBe("review");
      expect(state.composer.surface).toBe("composer");
      expect(state.commentDraft?.startSec).toBe(12);
    },
  );

  it("keeps the phone Listen layout of a commenter on Review", async () => {
    useDawStore.setState({ shellBreakpoint: "phone", guestMode: "comment" });
    await executePointerCommand("comment.draftAt", { atTime: 12 });
    expect(useDawStore.getState().stage).toBe("review");
    expect(useDawStore.getState().composer.draft?.resume).toBe(false);
  });
});
