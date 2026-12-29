import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VideoCameraResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import { videoCameraMedia } from "../test/videoMonitorFixtures";
import type { ProjectView } from "../types/project";
import {
  CAMERA_LIST_SETTLE_MS,
  useCameraListRefresh,
} from "./useCameraListRefresh";

const PATH = "/ep";

function camera(
  camera_id: string,
  label = camera_id,
  synced = false,
): VideoCameraResponse {
  const media = [videoCameraMedia({ synced })];
  return { camera_id, label, follows_track_id: "t1", wide: false, media };
}

/** What every tab gets after an edit of anyone. */
function projectLists(...cameras: VideoCameraResponse[]) {
  const rows = cameras.map(({ camera_id: id, media, ...rest }) => ({
    id,
    ...rest,
    synced: media.some((file) => file.synced),
    media_ids: media.map((file) => file.media_id),
    synced_media_ids: media
      .filter((file) => file.synced)
      .map((file) => file.media_id),
    proposed_starts: Object.fromEntries(
      media.flatMap(({ media_id, proposed }) =>
        proposed ? [[media_id, proposed.starts_at_sec]] : [],
      ),
    ),
  }));
  act(() =>
    useDawStore.setState({
      projectPath: PATH,
      project: { video: { cameras: rows } } as unknown as ProjectView,
    }),
  );
}

describe("useCameraListRefresh", () => {
  const refresh = vi.fn(async () => undefined);
  const show = (cameras: readonly VideoCameraResponse[] | null) =>
    renderHook(({ rows }) => useCameraListRefresh(PATH, rows, refresh), {
      initialProps: { rows: cameras },
    });
  const settle = () => {
    act(() => {
      vi.advanceTimersByTime(CAMERA_LIST_SETTLE_MS);
    });
  };

  beforeEach(() => {
    vi.useFakeTimers();
    refresh.mockClear();
    projectLists(camera("a"));
  });
  afterEach(() => {
    vi.useRealTimers();
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("reads again once when another tab adds, renames, syncs or removes a camera", () => {
    const { rerender } = show([camera("a")]);
    settle();
    expect(refresh).not.toHaveBeenCalled();

    projectLists(camera("b"), camera("a"));
    settle();
    expect(refresh).toHaveBeenCalledTimes(1);
    rerender({ rows: [camera("a"), camera("b")] });

    projectLists(camera("a", "Host"), camera("b"));
    settle();
    expect(refresh).toHaveBeenCalledTimes(2);
    rerender({ rows: [camera("a", "Host"), camera("b")] });

    projectLists(camera("a", "Host", true), camera("b"));
    settle();
    expect(refresh).toHaveBeenCalledTimes(3);
    rerender({ rows: [camera("a", "Host", true), camera("b")] });

    projectLists();
    settle();
    expect(refresh).toHaveBeenCalledTimes(4);
  });

  it("reads again when a camera gets another file, its sync, or loses it", () => {
    const one = camera("a", "Host", true);
    const two = (synced: boolean) => ({
      ...one,
      media: [...one.media, videoCameraMedia({ media_id: "later", synced })],
    });
    projectLists(two(false));
    const { rerender } = show([one]);
    settle();
    expect(refresh).toHaveBeenCalledTimes(1);
    rerender({ rows: [two(false)] });
    projectLists(two(true));
    settle();
    expect(refresh).toHaveBeenCalledTimes(2);
    rerender({ rows: [two(true)] });
    projectLists(one);
    settle();
    expect(refresh).toHaveBeenCalledTimes(3);
  });

  it("reads again when a place by timecode is suggested, changes or goes", () => {
    const silent = (starts_at_sec?: number): VideoCameraResponse => ({
      ...camera("a"),
      media: [
        videoCameraMedia({
          synced: false,
          proposed: starts_at_sec
            ? { lead_source_id: "host-mic", starts_at_sec }
            : null,
        }),
      ],
    });
    const { rerender } = show([silent()]);
    [silent(68.24), silent(63.24), silent()].forEach((now, before) => {
      projectLists(now);
      settle();
      expect(refresh).toHaveBeenCalledTimes(before + 1);
      rerender({ rows: [now] });
      settle();
      expect(refresh).toHaveBeenCalledTimes(before + 1);
    });
  });

  it("leaves it to this tab's own answer, and asks once where the host disagrees", () => {
    const { rerender } = show([camera("a")]);
    projectLists(camera("a"), camera("b"));
    rerender({ rows: [camera("a"), camera("b")] });
    settle();
    expect(refresh).not.toHaveBeenCalled();

    rerender({ rows: [camera("a")] });
    settle();
    rerender({ rows: [camera("a")] });
    settle();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("waits for the first load, and for the project on screen", () => {
    show(null);
    projectLists(camera("b"));
    settle();
    act(() => useDawStore.setState({ projectPath: "/other" }));
    show([camera("a")]);
    settle();
    expect(refresh).not.toHaveBeenCalled();
  });
});
