import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubIndexedDb } from "../test/fakeIndexedDb";
import { composerPatch, initialSession } from "./composerSession";
import { useDawStore } from "./dawStore";
import { appendOutbox, returnOutboxRow } from "./outboxStore";
import { collectKeptPosts, collectUnsent, useItemDrafts } from "./unsentText";

const anchor = { time: 1 } as never;

function composeWith(parts: { draft?: string; post?: string }) {
  useDawStore.setState(
    composerPatch({
      ...initialSession,
      draft:
        parts.draft === undefined
          ? null
          : { text: parts.draft, anchor, resume: false, typed: true },
      post: parts.post === undefined ? null : { id: 1, sentText: parts.post },
    }),
  );
}

beforeEach(() => useDawStore.setState(composerPatch(initialSession)));
afterEach(() => useDawStore.setState(composerPatch(initialSession)));

describe("collectUnsent", () => {
  it("is empty when nothing was typed", () => {
    expect(collectUnsent()).toEqual([]);
  });

  it("hands back the composer draft exactly as typed", () => {
    composeWith({ draft: "  two  spaces\nand a line  " });
    expect(collectUnsent()).toEqual([
      { label: "Your comment", text: "  two  spaces\nand a line  " },
    ]);
  });

  it("drops a draft that is only blank", () => {
    composeWith({ draft: " \n\t " });
    expect(collectUnsent()).toEqual([]);
  });

  it("takes the text of a Post still in flight when the draft is gone", () => {
    composeWith({ post: "on its way" });
    expect(collectUnsent()).toEqual([
      { label: "Your comment", text: "on its way" },
    ]);
  });

  it("lists the same words once when the draft and the Post in flight agree", () => {
    composeWith({ draft: "same", post: "same" });
    expect(collectUnsent()).toEqual([{ label: "Your comment", text: "same" }]);
  });

  const typed = (label: string, itemId: string, ...texts: string[]) => {
    const { result } = renderHook(() => useItemDrafts(label));
    act(() => {
      for (const text of texts) result.current.setText(itemId, text);
    });
    return result;
  };

  it("lists the composer first, then the items' drafts in the order they were begun", () => {
    composeWith({ draft: "comment" });
    typed("Your reply", "c1", "a", "abc");
    typed("Your note", "e1", "note");
    typed("Your reply", "c2", "   ");
    expect(collectUnsent()).toEqual([
      { label: "Your comment", text: "comment" },
      { label: "Your reply", text: "abc" },
      { label: "Your note", text: "note" },
    ]);
  });

  it("clears a sent draft, and keeps one that was typed meanwhile", () => {
    const first = typed("Your reply", "c1", " sent ");
    act(() => first.current.sent("c1", "sent"));
    expect(first.current.textOf("c1")).toBe("");
    act(() => first.current.setText("c1", "new words"));
    act(() => first.current.sent("c1", "sent"));
    expect(first.current.textOf("c1")).toBe("new words");
  });
});

describe("the comments this device keeps for a link", () => {
  const rows = new Map<string, unknown>();
  const hex = (n: number) => n.toString(16).padStart(32, "0");
  beforeEach(() => {
    rows.clear();
    stubIndexedDb(rows);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("hands back waiting and refused words after the composer's own, as typed", async () => {
    await appendOutbox("tok", {
      id: hex(1),
      kind: "comment",
      body: "  kept  words ",
      author: "Ana",
      created_at: 1,
      anchor: {
        timeline_start: 1,
        timeline_end: null,
        timeline_spans: null,
        track_ids: [],
        edit_decision_id: null,
      },
    });
    await appendOutbox("tok", {
      id: hex(2),
      kind: "reply",
      body: "a reply",
      author: "Ana",
      created_at: 2,
      parent_comment_id: "c1",
    });
    await returnOutboxRow("tok", hex(2), "No.", 403);
    composeWith({ draft: "typing now" });
    expect(collectUnsent(await collectKeptPosts("tok"))).toEqual([
      { label: "Your comment", text: "typing now" },
      { label: "Your comment", text: "  kept  words " },
      { label: "Your reply", text: "a reply" },
    ]);
  });

  it("hands back nothing when the saved comments cannot be read", async () => {
    rows.set("outbox:tok", "damaged");
    expect(await collectKeptPosts("tok")).toEqual([]);
  });
});
