import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import { minimalProject, sampleComment } from "../test/fixtures";
import { parseHistoryEntryId } from "../types/project";
import { useCommentActions } from "./useCommentActions";

const addCommentReply = vi.hoisted(() => vi.fn());
vi.mock("../api", () => ({
  addCommentReply,
  setCommentActionDone: vi.fn(),
}));

const key = shareProjectKey("tok");

beforeEach(() => {
  addCommentReply.mockReset();
  useDawStore
    .getState()
    .hydrate(key, minimalProject(), "comment", [
      "play",
      "view",
      "comment",
      "reply",
    ]);
});

describe("a guest's reply", () => {
  it("keeps one key for the same words on the same comment until it is sent, then takes a new one", async () => {
    addCommentReply
      .mockRejectedValueOnce(new Error("The host didn't answer."))
      .mockResolvedValue(undefined);
    const { result } = renderHook(
      () => useCommentActions({ role: "guest", author: "Ana" }),
      {
        wrapper: ({ children }) => (
          <DawProvider projectPath={key} initialProject={minimalProject()}>
            {children}
          </DawProvider>
        ),
      },
    );
    const one = sampleComment({ id: "c1" });
    const two = sampleComment({ id: "c2" });
    const send = async (comment: typeof one, text: string) => {
      await act(async () => {
        await result.current.reply(comment, text);
      });
      return addCommentReply.mock.lastCall?.[2].postKey;
    };
    const first = await send(one, "Thanks");
    expect(await send(one, "Thanks")).toBe(first);
    expect(await send(one, "Thanks")).not.toBe(first);
    expect(await send(two, "Thanks")).not.toBe(first);
  });

  it("names the show that its times were read on, which is the one when the first was typed", async () => {
    const at = (head: string) => {
      const project = minimalProject({ project_path: key });
      const head_id = parseHistoryEntryId(head)!;
      act(() =>
        useDawStore.setState({
          projectPath: key,
          project: { ...project, history: { ...project.history, head_id } },
        }),
      );
    };
    const { result } = renderHook(
      () => useCommentActions({ role: "guest", author: "Ana" }),
      {
        wrapper: ({ children }) => (
          <DawProvider projectPath={key} initialProject={minimalProject()}>
            {children}
          </DawProvider>
        ),
      },
    );
    const comment = sampleComment({ id: "c1" });
    at("begun");
    result.current.typing(comment, "");
    at("cut before the time");
    result.current.typing(comment, "As at 0:");
    at("cut meanwhile");
    result.current.typing(comment, "As at 0:1");
    await act(async () => {
      await result.current.reply(comment, "As at 0:10");
    });
    expect(addCommentReply.mock.lastCall?.[2].timesHeadId).toBe(
      "cut before the time",
    );
  });

  it.each([
    ["a guest's", key, undefined, "Reply posted"],
    ["the host's", "/tmp/p.json", undefined, "Reply posted"],
    [
      "a kept",
      key,
      { kept: true, id: "k1" },
      "Reply kept. It sends when you can reach the host.",
    ],
    ["a failed", key, new Error("No answer"), ""],
  ])(
    "tells a screen reader once about %s reply",
    async (_who, path, answer, line) => {
      addCommentReply.mockImplementation(async () => {
        if (answer instanceof Error) throw answer;
        return answer;
      });
      useDawStore.getState().hydrate(path, minimalProject());
      useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
      const { result } = renderHook(
        () =>
          useCommentActions({
            role: path === key ? "guest" : "host",
            author: "Ana",
          }),
        {
          wrapper: ({ children }) => (
            <DawProvider projectPath={path} initialProject={minimalProject()}>
              {children}
            </DawProvider>
          ),
        },
      );
      const before = useDawStore.getState().statusAnnouncementSeq;
      await act(async () => {
        await result.current.reply(sampleComment({ id: "c1" }), "Thanks");
      });
      const state = useDawStore.getState();
      expect(state.statusAnnouncement).toBe(line);
      expect(state.statusAnnouncementSeq - before).toBe(line ? 1 : 0);
      if (line === "Reply posted") expect(state.feedbackToast).toBeNull();
    },
  );

  it("projects guest reply errors with guest-safe advice", async () => {
    addCommentReply.mockRejectedValueOnce(
      new Error("Reply failed: internal error"),
    );
    const { result } = renderHook(
      () => useCommentActions({ role: "guest", author: "Ana" }),
      {
        wrapper: ({ children }) => (
          <DawProvider projectPath={key} initialProject={minimalProject()}>
            {children}
          </DawProvider>
        ),
      },
    );
    await act(async () => {
      await result.current.reply(sampleComment({ id: "c1" }), "Thanks");
    });
    expect(result.current.error).toBe("Reply failed. Try again in a moment.");
    expect(result.current.error).not.toContain("Commands and shortcuts");
  });
});
