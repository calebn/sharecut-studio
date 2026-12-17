import { describe, expect, it } from "vitest";
import {
  canSendNote,
  isRestrictedNote,
  type MarkerNoteItem,
  type NoteItem,
  noteSnippet,
  notesByTake,
  sortNotes,
  type TextNoteItem,
  visibleNotes,
} from "./notesRailModel";

const note = (over: Partial<TextNoteItem> & { id: string }): TextNoteItem => ({
  kind: "note",
  author: { id: "p_rosa", name: "Rosa" },
  text: "Hi",
  time: "12:04",
  visibility: "everyone",
  ...over,
});

const marker = (
  over: Partial<MarkerNoteItem> & { id: string },
): MarkerNoteItem => ({
  kind: "marker",
  author: { id: "p_jon", name: "Jon" },
  time: "12:04",
  ...over,
});

describe("sortNotes", () => {
  it("orders by the recording clock, not by arrival", () => {
    const sorted = sortNotes([
      note({ id: "c", time: "12:10" }),
      note({ id: "a", time: "9:59" }),
      note({ id: "b", time: "10:00" }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual(["a", "b", "c"]);
  });

  it("puts a session-level note first, at the session start", () => {
    const sorted = sortNotes([
      note({ id: "timed", time: "00:30" }),
      note({ id: "session", time: null }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual(["session", "timed"]);
  });

  it("orders take by take, since each take's clock starts at 0:00", () => {
    const sorted = sortNotes([
      note({ id: "t2-early", time: "0:10", take: 2 }),
      note({ id: "t1-late", time: "0:42", take: 1 }),
      note({ id: "t2-late", time: "0:30", take: 2 }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual([
      "t1-late",
      "t2-early",
      "t2-late",
    ]);
    expect(
      notesByTake(sorted).map((run) => [
        run.take,
        run.items.map((item) => item.id),
      ]),
    ).toEqual([
      [1, ["t1-late"]],
      [2, ["t2-early", "t2-late"]],
    ]);
  });

  it("keeps one run with no take when no row names a take", () => {
    const rows = [
      note({ id: "a", time: "0:01" }),
      note({ id: "b", time: "0:02" }),
    ];
    expect(notesByTake(rows)).toEqual([{ take: undefined, items: rows }]);
    expect(notesByTake([])).toEqual([]);
  });

  it("keeps arrival order on a tie without seq, without comparing ids as strings", () => {
    const sorted = sortNotes([
      note({ id: "n10", time: "12:04" }),
      note({ id: "n2", time: "12:04" }),
      note({ id: "s2", time: null }),
      note({ id: "s1", time: null }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual(["s2", "s1", "n10", "n2"]);
  });

  it("breaks equal-time and session-level ties deterministically by seq", () => {
    const sorted = sortNotes([
      note({ id: "eq-3", time: "12:04", seq: 300 }),
      note({ id: "s-2", time: null, seq: 20 }),
      note({ id: "eq-1", time: "12:04", seq: 100 }),
      note({ id: "s-1", time: null, seq: 10 }),
      note({ id: "eq-2", time: "12:04", seq: 200 }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual([
      "s-1",
      "s-2",
      "eq-1",
      "eq-2",
      "eq-3",
    ]);
  });

  it("reads hours and does not mix up 10:00 and 9:00", () => {
    const sorted = sortNotes([
      note({ id: "ten", time: "10:00" }),
      note({ id: "nine", time: "9:00" }),
      note({ id: "hours", time: "1:02:03" }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual(["nine", "ten", "hours"]);
  });

  it("does not change its input", () => {
    const input = [
      note({ id: "b", time: "12:10" }),
      note({ id: "a", time: "12:01" }),
    ];
    sortNotes(input);
    expect(input.map((item) => item.id)).toEqual(["b", "a"]);
  });
});

describe("visibleNotes", () => {
  const items: NoteItem[] = [
    marker({ id: "mark", author: { id: "p_jon", name: "Jon" } }),
    note({
      id: "all",
      visibility: "everyone",
      author: { id: "p_rosa", name: "Rosa" },
    }),
    note({
      id: "hosts",
      visibility: "hosts",
      author: { id: "p_rosa", name: "Rosa" },
    }),
    note({
      id: "mine",
      visibility: "hosts",
      author: { id: "p_maya", name: "Maya" },
    }),
  ];

  it("shows hosts and producers every row", () => {
    expect(visibleNotes(items, "host", "p_maya")).toHaveLength(4);
    expect(visibleNotes(items, "producer", "p_jon")).toHaveLength(4);
  });

  it("shows a guest the markers, everyone-notes and their own notes", () => {
    expect(
      visibleNotes(items, "guest", "p_maya").map((item) => item.id),
    ).toEqual(["mark", "all", "mine"]);
  });

  it("hides another guest's hosts-only note from a guest", () => {
    expect(
      visibleNotes(items, "guest", "p_sam").map((item) => item.id),
    ).toEqual(["mark", "all"]);
  });

  it("keeps two namesakes apart by stable author.id and never matches display name", () => {
    const namesakeItems: NoteItem[] = [
      note({
        id: "alex-1-hosts",
        visibility: "hosts",
        author: { id: "p_alex_1", name: "Alex" },
      }),
      note({
        id: "alex-2-hosts",
        visibility: "hosts",
        author: { id: "p_alex_2", name: "Alex" },
      }),
    ];
    expect(
      visibleNotes(namesakeItems, "guest", "p_alex_1").map((item) => item.id),
    ).toEqual(["alex-1-hosts"]);
    expect(
      visibleNotes(namesakeItems, "guest", "Alex").map((item) => item.id),
    ).toEqual([]);
  });

  it("falls back to mine === true only when author.id is absent", () => {
    const legacyMine = note({
      id: "legacy",
      visibility: "hosts",
      author: { name: "Alex" },
      mine: true,
    });
    expect(
      visibleNotes([legacyMine], "guest", "").map((item) => item.id),
    ).toEqual(["legacy"]);
  });

  it("shows a guest nothing private when selfId is empty", () => {
    expect(visibleNotes(items, "guest", "").map((item) => item.id)).toEqual([
      "mark",
      "all",
    ]);
  });
});

describe("noteSnippet and restriction", () => {
  it("reads a marker as Marker and a note as its text", () => {
    expect(noteSnippet(marker({ id: "m" }))).toBe("Marker");
    expect(noteSnippet(note({ id: "n", text: "  Keep this.  " }))).toBe(
      "Keep this.",
    );
  });

  it("restricts only a hosts-only text note", () => {
    expect(isRestrictedNote(note({ id: "h", visibility: "hosts" }))).toBe(true);
    expect(isRestrictedNote(note({ id: "e", visibility: "everyone" }))).toBe(
      false,
    );
    expect(isRestrictedNote(marker({ id: "m" }))).toBe(false);
  });
});

describe("canSendNote", () => {
  it("needs a word that is not only spaces", () => {
    expect(canSendNote("")).toBe(false);
    expect(canSendNote("   \n ")).toBe(false);
    expect(canSendNote(" ok ")).toBe(true);
  });
});
