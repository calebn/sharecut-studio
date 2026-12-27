import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { composing, noComposer } from "../test/composerStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { dispatchComposer } from "./composer";
import { clearRegisteredCommands } from "./execute";
import { registerDawCommands } from "./register";

const at = (startSec: number) => ({ startSec, endSec: null });
const playing = () => useDawStore.getState().isPlaying;

function startRangePreview() {
  useDawStore.getState().beginSourcePreview({
    ownerId: "selected-range",
    media: { kind: "rendered", url: "blob:range" },
    startSec: 0,
    endSec: 3,
  });
}

function join(path = "share:tok") {
  useDawStore.getState().hydrate(
    path,
    minimalProject({
      tracks: [sampleTrack({ stem_is_fresh: true })],
      timeline_duration_sec: 600,
    }),
    path.startsWith("share:") ? "comment" : undefined,
    path.startsWith("share:") ? ["view", "comment"] : undefined,
  );
  useDawStore.setState({
    stage: "review",
    ...noComposer,
    isPlaying: false,
    playStartSec: null,
  });
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  join();
});

describe("dispatchComposer against the real transport", () => {
  it("stops an audible range preview on Listen Comment and leaves a paused episode paused", () => {
    startRangePreview();
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    expect(useDawStore.getState().sourcePreview).toBeNull();

    dispatchComposer({ type: "close" });
    expect(playing()).toBe(false);
  });

  it("pauses episode playback behind a preview and resumes the episode on Close", () => {
    useDawStore.getState().setIsPlaying(true);
    startRangePreview();
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    expect(useDawStore.getState().sourcePreview).toBeNull();
    expect(playing()).toBe(false);

    dispatchComposer({ type: "close" });
    expect(playing()).toBe(true);
  });

  it("leaves a preview playing when Comment opens outside Listen", () => {
    startRangePreview();
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: false,
    });
    expect(useDawStore.getState().sourcePreview?.playing).toBe(true);
    expect(playing()).toBe(false);
  });

  it.each(["close", "post"] as const)(
    "keeps a preview started while composing when the listener uses %s",
    (leave) => {
      useDawStore.getState().setIsPlaying(true);
      dispatchComposer({
        type: "open",
        anchor: at(5),
        replacePin: false,
        listen: true,
      });
      expect(playing()).toBe(false);
      startRangePreview();

      if (leave === "post") {
        dispatchComposer({ type: "type", text: "Check this", fresh: at(5) });
        dispatchComposer({ type: "postStart", id: 1 });
        dispatchComposer({ type: "postDone", id: 1 });
      } else {
        dispatchComposer({ type: "close" });
      }
      expect(useDawStore.getState().commentDraft).toBeNull();
      expect(useDawStore.getState().sourcePreview?.playing).toBe(true);
      expect(playing()).toBe(false);
    },
  );

  it("pauses the episode for a Listen comment when a source preview has ended", () => {
    const state = useDawStore.getState();
    state.setIsPlaying(true);
    startRangePreview();
    const preview = useDawStore.getState().sourcePreview!;
    state.updateSourcePreview(preview.ownerId, preview.generation, 3, true);

    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    expect(playing()).toBe(false);
    expect(useDawStore.getState().sourcePreview).toBeNull();
    expect(useDawStore.getState().composer.draft?.resume).toBe(true);

    dispatchComposer({ type: "close" });
    expect(playing()).toBe(true);
  });

  it("plays on when the guest may no longer comment mid-compose", () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    expect(playing()).toBe(false);
    expect(useDawStore.getState().composer.draft?.resume).toBe(true);
    dispatchComposer({ type: "reset" });
    expect(playing()).toBe(true);
    expect(useDawStore.getState().composer).toEqual(noComposer.composer);
  });

  it("keeps the pause's promise through a second open that is not Listen", () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    dispatchComposer({
      type: "open",
      anchor: at(40),
      replacePin: true,
      listen: false,
    });
    expect(playing()).toBe(false);
    expect(useDawStore.getState().commentDraft).toMatchObject(at(40));
    dispatchComposer({ type: "postStart", id: 1 });
    dispatchComposer({ type: "postDone", id: 1 });
    expect(playing()).toBe(true);
  });

  it("plays on at Close after a second open that is not Listen", () => {
    useDawStore.setState({ isPlaying: true, playStartSec: 0 });
    dispatchComposer({
      type: "open",
      anchor: at(5),
      replacePin: false,
      listen: true,
    });
    dispatchComposer({
      type: "open",
      anchor: at(40),
      replacePin: true,
      listen: false,
    });
    dispatchComposer({ type: "close" });
    expect(playing()).toBe(true);
  });
});

describe("a held pause and a change of stage or project", () => {
  it("does not start playback when the stage changes", () => {
    join("/p");
    useDawStore.setState({ ...composing(at(5), { resume: true }) });
    useDawStore.getState().openStage("edit");
    expect(useDawStore.getState().commentDraft).toBeNull();
    expect(useDawStore.getState().composer).toEqual(noComposer.composer);
    expect(playing()).toBe(false);
  });

  it("does not start the new project playing when the project changes", () => {
    join("/p");
    useDawStore.setState({ ...composing(at(5), { resume: true }) });
    useDawStore
      .getState()
      .hydrate(
        "/q",
        minimalProject({ tracks: [sampleTrack({ stem_is_fresh: true })] }),
      );
    expect(useDawStore.getState().composer).toEqual(noComposer.composer);
    expect(playing()).toBe(false);
  });
});
