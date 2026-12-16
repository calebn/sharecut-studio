import { describe, expect, it } from "vitest";
import {
  chapterTargetId,
  deliverVisibleOutputs,
  findChapterByTarget,
  parseDeliverTarget,
  resolveDeliverDeepLink,
} from "./deliverLinks";

describe("deliverLinks", () => {
  it("parses deliver/<output>[/<item>] and bare <output>[/<item>] targets", () => {
    expect(parseDeliverTarget("deliver/chapters/12:Intro")).toEqual({
      output: "chapters",
      item: "12:Intro",
    });
    expect(parseDeliverTarget("episode/transcript")).toEqual({
      output: "episode",
      item: "transcript",
    });
    expect(parseDeliverTarget("deliver/feed/intro")).toEqual({
      output: "feed",
      item: "intro",
    });
    expect(parseDeliverTarget("deliver/chapters/30%3APart%202")).toEqual({
      output: "chapters",
      item: "30:Part 2",
    });
    expect(parseDeliverTarget("deliver/unknown/foo")).toEqual({
      output: null,
      item: null,
    });
  });

  it("filters outputs by role and falls back cleanly for hidden or unknown targets", () => {
    expect(deliverVisibleOutputs("host")).toEqual([
      "episode",
      "chapters",
      "listen",
      "feed",
      "clips",
    ]);
    expect(deliverVisibleOutputs("editor")).toEqual([
      "episode",
      "chapters",
      "feed",
    ]);
    expect(deliverVisibleOutputs("viewer")).toEqual([]);
    expect(deliverVisibleOutputs("commenter")).toEqual([]);

    expect(resolveDeliverDeepLink("deliver/listen", "editor")).toEqual({
      kind: "deliver",
      output: null,
      item: null,
    });
    expect(resolveDeliverDeepLink("deliver/clips/c1", "editor")).toEqual({
      kind: "deliver",
      output: null,
      item: null,
    });
    expect(resolveDeliverDeepLink("deliver/chapters/ch-0", "editor")).toEqual({
      kind: "deliver",
      output: "chapters",
      item: "ch-0",
    });
    expect(resolveDeliverDeepLink("deliver/episode", "viewer")).toEqual({
      kind: "redirect",
      stage: "review",
    });
    expect(resolveDeliverDeepLink("deliver/feed/intro", "commenter")).toEqual({
      kind: "redirect",
      stage: "review",
    });
  });

  it("matches chapters by id, timestamp+title, or title", () => {
    const chapters = [
      { id: "ch-0", at: 12.5, title: "Intro" },
      { id: "ch-1", at: 64, title: "Guest chat" },
    ];
    expect(findChapterByTarget(chapters, "ch-1")?.title).toBe("Guest chat");
    expect(
      findChapterByTarget(chapters, chapterTargetId(12.5, "Intro"))?.id,
    ).toBe("ch-0");
    expect(findChapterByTarget(chapters, "Guest chat")?.id).toBe("ch-1");
    expect(findChapterByTarget(chapters, "999:Removed")).toBeNull();
  });
});
