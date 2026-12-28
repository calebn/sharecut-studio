import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { programView } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import type { ProjectView } from "../types/project";
import type { GuestReviewPicturePayload } from "../types/reviewPicture";
import { useCommentPicture } from "./useCommentPicture";

const PICTURE: GuestReviewPicturePayload = {
  enabled: true,
  manifest: {
    manifestVersion: "v1",
    entries: [{ tier: "proxy_360p", uri: "review/tok-1/360p/seg-0.mp4" }],
  },
};
const HOST = "/episodes/a b/episode.sharecut";
const VIEW = ["view", "play", "comment"];

/** Video is on for the host through this computer, and for a guest through the link. */
function picturesOf(video = true) {
  const host = { ...modelsApi({ status: modelStatus(registryRows()) }), video };
  return renderHook(() => useCommentPicture(), {
    wrapper: ({ children }) => (
      <ModelsContext.Provider value={host}>{children}</ModelsContext.Provider>
    ),
  }).result.current;
}

function hostPictures(project: Partial<ProjectView>, video = true) {
  act(() =>
    useDawStore
      .getState()
      .hydrate(HOST, minimalProject(project), null, null, null, false, false),
  );
  return picturesOf(video);
}

function guestPictures(
  review_picture: GuestReviewPicturePayload | null,
  { mode = "review", caps = VIEW, video = true } = {},
) {
  act(() =>
    useDawStore
      .getState()
      .hydrate(
        "share:tok-1",
        minimalProject({ review_picture }),
        mode,
        caps,
        null,
        false,
        video,
      ),
  );
  return picturesOf(false);
}

describe("useCommentPicture", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.useFakeTimers({ now: 1000 });
  });
  afterEach(() => {
    vi.useRealTimers();
    window.localStorage.clear();
  });

  it("gives the host the edited show's picture, only with video on and cameras", () => {
    expect(hostPictures({})(83.5)).toBeUndefined();
    expect(hostPictures({ video: programView() }, false)(83.5)).toBeUndefined();
    const at = hostPictures({ video: programView() });
    expect(at(83.5)).toBe(
      "/api/video/frame?path=%2Fepisodes%2Fa%20b%2Fepisode.sharecut&at_sec=83.5&v=1000",
    );
    expect(at(-1)).toBeUndefined();
    expect(at(Number.NaN)).toBeUndefined();
  });

  it("changes the address after the show changes, and not before", () => {
    expect(hostPictures({ video: programView() })(1)).toMatch(/v=1000$/);
    vi.setSystemTime(2000);
    expect(picturesOf()(1)).toMatch(/v=1000$/);
    expect(hostPictures({ video: programView() })(1)).toMatch(/v=2000$/);
  });

  it("gives a guest their link's picture, and none where the link or guest has none", () => {
    expect(guestPictures(PICTURE)(6)).toBe(
      "/api/review/tok-1/frame?at_sec=6&v=1000",
    );
    expect(guestPictures(null)(6)).toBeUndefined();
    expect(guestPictures({ ...PICTURE, enabled: false })(6)).toBeUndefined();
    expect(guestPictures(PICTURE, { video: false })(6)).toBeUndefined();
    expect(
      guestPictures(PICTURE, { mode: "listen", caps: ["play"] })(6),
    ).toBeUndefined();
    window.localStorage.setItem(
      "sharecut:review-picture:save-data:share:tok-1",
      "off",
    );
    expect(guestPictures(PICTURE)(6)).toBeUndefined();
  });
});
