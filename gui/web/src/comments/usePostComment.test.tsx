import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { dispatchComposer } from "../commands/composer";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { parseHistoryEntryId } from "../types/project";
import { usePostComment } from "./usePostComment";

const createComment = vi.hoisted(() => vi.fn());
vi.mock("../api", () => ({ createComment }));

describe("usePostComment track scope", () => {
  it("sends the tracks the person chose, else the whole session", async () => {
    createComment.mockResolvedValue(null);
    const { result } = renderHook(() => usePostComment());
    await act(async () => {
      await result.current.post({ body: "A", author: "Sam", trackIds: ["t2"] });
    });
    expect(createComment).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({ trackIds: ["t2"] }),
    );
    await act(async () => {
      await result.current.post({ body: "B", author: "Sam", trackIds: [] });
    });
    expect(createComment).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({ trackIds: [] }),
    );
  });
});

describe("usePostComment after an edit landed while the person typed", () => {
  it("sends the step that the draft's times were read at, else the one on screen", async () => {
    createComment.mockReset().mockResolvedValue(null);
    const at = (head: string) => {
      const project = minimalProject();
      return {
        ...project,
        history: { ...project.history, head_id: parseHistoryEntryId(head)! },
      };
    };
    useDawStore.getState().hydrate("/tmp/p.json", at("before-cut"));
    dispatchComposer({
      type: "type",
      text: "T",
      fresh: { startSec: 5, endSec: null },
    });
    act(() => useDawStore.getState().setProject(at("after-cut")));
    const { result } = renderHook(() => usePostComment());
    const steps: unknown[] = [];
    for (const body of ["Typed over the cut", "Posted at once"]) {
      await act(async () => {
        await result.current.post({ body, author: "Sam" });
      });
      steps.push(createComment.mock.lastCall?.[1].timesHeadId);
      act(() => dispatchComposer({ type: "discard" }));
    }
    expect(steps).toEqual(["before-cut", "after-cut"]);
  });
});

describe("usePostComment for a guest whose host does not answer", () => {
  it("says the comment is kept, not failed, so the field clears", async () => {
    createComment.mockReset().mockResolvedValue({ kept: true, id: "k" });
    const { result } = renderHook(() => usePostComment());
    let posted: Awaited<ReturnType<typeof result.current.post>> | undefined;
    await act(async () => {
      posted = await result.current.post({ body: "Hi", author: "Sam" });
    });
    expect(posted).toEqual({ ok: true, comment: null, kept: true });
    expect(result.current.error).toBeNull();
  });

  it("sends the same key again for the same words after a failure, and a new one after a success", async () => {
    createComment
      .mockReset()
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValue(null);
    const { result } = renderHook(() => usePostComment());
    const keys: unknown[] = [];
    for (const body of ["Same", "Same", "Same"]) {
      await act(async () => {
        await result.current.post({ body, author: "Sam" });
      });
      keys.push(createComment.mock.lastCall?.[1].postKey);
    }
    expect(keys[0]).toMatch(/^[0-9a-f]{32}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
  });
});

describe("usePostComment while the selected words are refreshing", () => {
  beforeEach(() => {
    createComment.mockReset();
    useDawStore.getState().hydrate(
      "share:tok",
      minimalProject({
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
      playheadSec: 40,
      selection: {
        kind: "transcriptRange",
        trackId: "speaker",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 1,
      },
    });
  });

  it("posts nothing, says why, and does not use the playhead", async () => {
    const { result } = renderHook(() => usePostComment());
    let posted: Awaited<ReturnType<typeof result.current.post>> | undefined;
    await act(async () => {
      posted = await result.current.post({ body: "Hi", author: "Sam" });
    });
    expect(posted).toEqual({ ok: false });
    expect(result.current.error).toBe(
      "Refreshing the transcript. Try again in a moment.",
    );
    expect(createComment).not.toHaveBeenCalled();
  });

  it("formats failed comment posts with guest-safe advice in a guest session", async () => {
    createComment
      .mockReset()
      .mockRejectedValue(new Error("Save failed: internal error"));
    useDawStore
      .getState()
      .hydrate("share:tok", minimalProject(), "comment", ["view", "comment"]);
    const { result } = renderHook(() => usePostComment());
    await act(async () => {
      await result.current.post({ body: "Hi", author: "Sam" });
    });
    expect(result.current.error).toBe("Save failed. Try again in a moment.");
    expect(result.current.error).not.toContain("Commands and shortcuts");
  });
});
