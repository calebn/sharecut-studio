import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { addRecordVideo, deleteRecordVideo } from "../../api/recordVideo";
import { useDawStore } from "../../state/dawStore";
import { useUnusedVideoActions } from "./useUnusedVideoActions";

vi.mock("../../api/recordVideo", () => ({
  addRecordVideo: vi.fn(),
  deleteRecordVideo: vi.fn(),
  revealRecordVideo: vi.fn(),
}));

const target = {
  sessionId: "s1",
  participantId: "p_ava",
  name: "Ava",
  segments: [{ take_index: 0, segment_index: 0 }],
};
const segment = { take_index: 0, segment_index: 0, reason: null };

function actions() {
  const refresh = vi.fn();
  const { result } = renderHook(() =>
    useUnusedVideoActions({
      projectPath: "/p",
      busyKey: null,
      setBusyKey: vi.fn(),
      refresh,
    }),
  );
  return { result, refresh };
}

describe("camera video the project does not use", () => {
  const announced = vi.fn();
  beforeEach(() => {
    announced.mockReset();
    vi.mocked(addRecordVideo).mockReset();
    vi.mocked(deleteRecordVideo).mockReset();
    useDawStore.setState({ announceStatus: announced });
  });

  it.each([
    ["added", "Added Ava's camera video to the timeline."],
    [
      "waiting",
      "Ava's camera video isn't on the timeline yet. ShareCut adds it when it can.",
    ],
    ["failed", "Couldn't add all of Ava's camera video to the timeline."],
  ] as const)("says when a segment was %s", async (outcome, said) => {
    vi.mocked(addRecordVideo).mockResolvedValue({
      segments: [{ ...segment, result: outcome }],
    });
    const { result, refresh } = actions();
    await act(() => result.current.addVideo(target));
    expect(addRecordVideo).toHaveBeenCalledWith(
      "/p",
      "s1",
      "p_ava",
      target.segments,
    );
    expect(announced.mock.calls[0]?.[0]).toBe(said);
    expect(refresh).toHaveBeenCalledOnce();
  });

  it.each([
    [
      ["waiting_audio"],
      "Add Ava's audio to the episode first, then add the video.",
    ],
    [
      ["segment_overlap"],
      "Ava's camera video overlaps video already on the timeline, so it wasn't added.",
    ],
    [
      ["project_refused"],
      "Couldn't add all of Ava's camera video to the timeline.",
    ],
    [
      ["segment_overlap", "waiting_audio"],
      "Add Ava's audio to the episode first, then add the video.",
    ],
  ])("says why a segment failed: %s", async (reasons, said) => {
    vi.mocked(addRecordVideo).mockResolvedValue({
      segments: reasons.map((reason, segment_index) => ({
        take_index: 0,
        segment_index,
        result: "failed",
        reason,
      })),
    });
    const { result } = actions();
    await act(() => result.current.addVideo(target));
    expect(announced.mock.calls[0]?.[0]).toBe(said);
  });

  it("says when a file is still there, and why a delete was refused", async () => {
    vi.mocked(deleteRecordVideo).mockResolvedValueOnce({
      segments: [{ take_index: 0, segment_index: 0, deleted: false }],
    });
    vi.mocked(deleteRecordVideo).mockRejectedValueOnce(new Error("gone"));
    const { result, refresh } = actions();
    await act(() => result.current.deleteVideo(target));
    await act(() => result.current.deleteVideo(target));
    expect(announced.mock.calls.map((call) => call[0])).toEqual([
      "Some of Ava's camera video couldn't be deleted.",
      "Could not delete Ava's camera video: gone",
    ]);
    expect(refresh).toHaveBeenCalledTimes(2);
  });
});
