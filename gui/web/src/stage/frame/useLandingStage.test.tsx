import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { writeOpenIntent } from "../../utils/openIntent";
import { useLandingStage } from "./useLandingStage";

const PATH = "/tmp/test/episode.sharecut";

function open(guestMode: string | null = null) {
  useDawStore.setState({
    projectPath: PATH,
    guestMode,
    stage: "edit",
    landingSettled: false,
    project: minimalProject({ tracks: [sampleTrack()] }),
  });
}

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
});

describe("useLandingStage", () => {
  it("opens the stage a Home card named, once", () => {
    open();
    writeOpenIntent(PATH, { stage: "deliver" });
    renderHook(() => useLandingStage());
    expect(useDawStore.getState().stage).toBe("deliver");
    expect(sessionStorage.length).toBe(0);
  });

  it("says where the videos go that Home left out of its import", () => {
    open();
    const names = ["Ava.mp4"];
    writeOpenIntent(PATH, { leftOut: { names, cameras: true } });
    const { unmount } = renderHook(() => useLandingStage());
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message:
        "Ava.mp4 is a video. Add it in Video, Cameras, and its sound comes with it.",
      action: { label: "Open Cameras" },
    });
    expect(sessionStorage.length).toBe(0);
    unmount();

    open();
    writeOpenIntent(PATH, { leftOut: { names, cameras: false } });
    renderHook(() => useLandingStage());
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message:
        "Ava.mp4 is not an audio file. WAV, MP3, M4A, FLAC, AIFF and OGG work.",
      action: null,
    });
  });

  it("falls back to the landing rule without an intent", () => {
    open();
    renderHook(() => useLandingStage());
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().landingSettled).toBe(true);
  });

  it("never opens a stage the role may not use", () => {
    open("view");
    writeOpenIntent(PATH, { stage: "deliver" });
    renderHook(() => useLandingStage());
    expect(useDawStore.getState().stage).toBe("review");
  });
});
