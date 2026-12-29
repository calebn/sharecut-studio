import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "./dawStore";
import { emptyProgramSession } from "./programSessionSlice";

const PATH = "/episodes/ep/episode.sharecut";

beforeEach(() => {
  useDawStore.setState({ programSession: null });
});

describe("programSession slice", () => {
  it("starts null so every Program predicate reads one value", () => {
    expect(useDawStore.getState().programSession).toBeNull();
  });

  it("opens an empty session for a host path", () => {
    useDawStore.getState().setProgramSession(emptyProgramSession(PATH));
    expect(useDawStore.getState().programSession).toEqual({
      hostPath: PATH,
      livePin: null,
      previewIndex: null,
      gridLayout: null,
      reviewShotId: null,
      reviewRoster: [],
      timelineShotId: null,
      inFlightShotIds: [],
      studioOpen: false,
      editPictureShown: false,
      studioIntent: null,
      previewBuild: [],
      timelineReloads: 0,
      fileManifests: {},
    });
  });

  it("patches an open session and ignores a patch with no session", () => {
    useDawStore.getState().patchProgramSession({ studioOpen: true });
    expect(useDawStore.getState().programSession).toBeNull();
    useDawStore.getState().setProgramSession(emptyProgramSession(PATH));
    useDawStore
      .getState()
      .patchProgramSession({ studioOpen: true, reviewShotId: "s1" });
    expect(useDawStore.getState().programSession).toMatchObject({
      hostPath: PATH,
      studioOpen: true,
      reviewShotId: "s1",
    });
  });
});
