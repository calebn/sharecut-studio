import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectView } from "../types/project";
import { useDawStore } from "./dawStore";

const headAt = (head: string) =>
  useDawStore.setState({
    project: { history: { head_id: head } } as unknown as ProjectView,
  });
const say = (message: string, options = {}) =>
  useDawStore.getState().announceStatus(message, options);
const toast = () => useDawStore.getState().feedbackToast;

describe("merged edit toasts", () => {
  beforeEach(() => {
    useDawStore.setState({ feedbackToast: null, project: null });
  });

  it("reports current losses live and accumulated losses in the merged toast", () => {
    headAt("h0");
    say("Ripple deleted clip", {
      undo: "h1",
      kind: "delete",
      droppedChapterTitles: ["A, B", "A, B", ""],
    });
    expect(toast()?.message).toBe(
      'Ripple deleted clip. Removed chapters: "A, B", "A, B", A chapter',
    );
    headAt("h1");
    say("Deleted clip", { undo: "h2", kind: "delete" });
    expect(useDawStore.getState().statusAnnouncement).toBe("Deleted clip");
    expect(toast()?.message).toBe(
      '2 deletes. Removed chapters: "A, B", "A, B", A chapter',
    );
    headAt("h2");
    say("Ripple deleted clip", {
      undo: "h3",
      kind: "delete",
      droppedChapterTitles: ["Long title"],
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      'Ripple deleted clip. Removed chapter: "Long title"',
    );
    expect(toast()?.message).toBe(
      '3 deletes. Removed chapters: "A, B", "A, B", A chapter, "Long title"',
    );
    expect(toast()?.merged?.entries).toEqual(["h3", "h2", "h1"]);
  });

  it.each(["", " ", "\ufeff", "\u0085", "\u001c\u001f", "\u200b\u2060\u00ad"])(
    "describes legacy blank title %j without changing the receipt",
    (title) => {
      headAt("h0");
      say("Cut", { undo: "h1", kind: "cut", droppedChapterTitles: [title] });
      expect(toast()?.message).toBe("Cut. Removed chapter: A chapter");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut. Removed chapter: A chapter",
      );
      expect(toast()?.droppedChapterTitles).toEqual([title]);
    },
  );

  it("avoids double periods when a message already ends with a period", () => {
    headAt("h0");
    say("Applied 1, held 1. Cut is held: reason.", {
      undo: "h1",
      droppedChapterTitles: ["Intro"],
    });
    expect(toast()?.message).toBe(
      'Applied 1, held 1. Cut is held: reason. Removed chapter: "Intro"',
    );
  });

  it("does not carry losses across a refused merge", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut", droppedChapterTitles: ["old"] });
    headAt("other");
    say("Cut", { undo: "h2", kind: "cut", droppedChapterTitles: ["new"] });
    expect(toast()?.message).toBe('Cut. Removed chapter: "new"');
  });

  it("keeps loss through a lapsed merge and drops it after undo", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut", droppedChapterTitles: ["Old"] });
    headAt("h2");
    useDawStore.getState().dropFeedbackUndo(toast()!.id);
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.message).toBe('2 cuts. Removed chapter: "Old"');
    headAt("h3");
    useDawStore.getState().dropFeedbackUndo(toast()!.id, true);
    say("Cut", { undo: "h3", kind: "cut" });
    expect(toast()?.message).toBe("Cut");
  });

  it("does not attach receipt metadata to errors or edits without Undo", () => {
    headAt("h0");
    say("Failed", {
      tone: "error",
      undo: "h1",
      droppedChapterTitles: ["Hidden"],
    });
    expect(toast()?.message).toBe("Failed");
    expect(toast()?.droppedChapterTitles).toBeUndefined();
    say("Queued", { droppedChapterTitles: ["Hidden"] });
    expect(toast()?.message).toBe("Queued");
    expect(toast()?.droppedChapterTitles).toBeUndefined();
  });

  it("retains a long quoted title when a loss follows a no-loss edit", () => {
    const title = 'A "quoted", long chapter ' + "x".repeat(300);
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut", { undo: "h2", kind: "cut", droppedChapterTitles: [title] });
    expect(toast()?.message).toBe(
      `2 cuts. Removed chapter: ${JSON.stringify(title)}`,
    );
    expect(useDawStore.getState().statusAnnouncement).toBe(
      `Cut. Removed chapter: ${JSON.stringify(title)}`,
    );
  });

  it("leaves a lone edit unmerged", () => {
    headAt("h0");
    say("Cut to clipboard", { undo: "h1", kind: "cut" });
    expect(toast()?.merged).toBeNull();
    expect(toast()?.message).toBe("Cut to clipboard");
  });

  it("folds a second edit of the same kind into one toast, newest first", () => {
    headAt("h0");
    say("Cut to clipboard", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut to clipboard", { undo: "h2", kind: "cut" });
    expect(toast()?.message).toBe("2 cuts");
    expect(toast()?.undo).toBe("h2");
    expect(toast()?.merged).toEqual({ entries: ["h2", "h1"] });
  });

  it("keeps the newest entry as Undo and grows the count", () => {
    headAt("h0");
    say("Deleted clip", { undo: "h1", kind: "delete" });
    headAt("h1");
    say("Deleted clip", { undo: "h2", kind: "delete" });
    headAt("h2");
    say("Deleted clip", { undo: "h3", kind: "delete" });
    expect(toast()?.message).toBe("3 deletes");
    expect(toast()?.merged?.entries).toEqual(["h3", "h2", "h1"]);
  });

  it("does not merge across kinds", () => {
    headAt("h0");
    say("Cut to clipboard", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Split at 0:04", { undo: "h2", kind: "split" });
    expect(toast()?.merged).toBeNull();
    expect(toast()?.message).toBe("Split at 0:04");
  });

  it("does not merge when something else moved the head in between", () => {
    headAt("h0");
    say("Cut to clipboard", { undo: "h1", kind: "cut" });
    headAt("hx");
    say("Cut to clipboard", { undo: "h3", kind: "cut" });
    expect(toast()?.merged).toBeNull();
  });

  it("does not merge a toast that carries an action or no kind", () => {
    headAt("h0");
    say("Cut", {
      undo: "h1",
      kind: "cut",
      action: { label: "Cut all", run: () => {} },
    });
    headAt("h1");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged).toBeNull();
    headAt("h2");
    say("Moved clips", { undo: "h3" });
    headAt("h3");
    say("Moved clips", { undo: "h4" });
    expect(toast()?.merged).toBeNull();
  });

  it("merges when the reply beats the snapshot (head already at the standing baseHead)", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h0");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged?.entries).toEqual(["h2", "h1"]);
  });

  it("merges when the snapshot already shows the new entry", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h2");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged?.entries).toEqual(["h2", "h1"]);
  });

  it("never folds the same entry twice", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut", { undo: "h1", kind: "cut" });
    expect(toast()?.merged).toBeNull();
  });

  it("does not merge an error, a gesture or a reverse", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut failed", { undo: "h2", kind: "cut", tone: "error" });
    expect(toast()?.merged).toBeNull();
    headAt("h2");
    say("Cut", { undo: "h3", kind: "cut", gesture: true });
    expect(toast()?.merged).toBeNull();
  });

  it("gives a merged toast a fresh id so its lifetime restarts", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    const first = toast()?.id;
    headAt("h1");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.id).not.toBe(first);
  });

  it("starts again at one after the toast is dismissed", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    useDawStore.getState().dismissFeedbackToast(toast()!.id);
    headAt("h1");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged).toBeNull();
  });

  it("merges when the head moves first and the Undo of the standing toast has already lapsed", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut", { undo: "h2", kind: "cut" });
    headAt("h3");
    useDawStore.getState().dropFeedbackUndo(toast()!.id);
    expect(toast()?.undo).toBeNull();
    say("Cut", { undo: "h3", kind: "cut" });
    expect(toast()?.merged?.entries).toEqual(["h3", "h2", "h1"]);
    expect(toast()?.message).toBe("3 cuts");
  });

  it("does not merge into a lapsed toast once the moment has passed", () => {
    vi.useFakeTimers();
    try {
      headAt("h0");
      say("Cut", { undo: "h1", kind: "cut" });
      headAt("h1");
      useDawStore.getState().dropFeedbackUndo(toast()!.id);
      vi.advanceTimersByTime(2000);
      headAt("h2");
      say("Cut", { undo: "h2", kind: "cut" });
      expect(toast()?.merged).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not count an entry that Ctrl+Z already undid", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    useDawStore.getState().dropFeedbackUndo(toast()!.id, true);
    headAt("h2");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged).toBeNull();
    expect(toast()?.message).toBe("Cut");
  });

  it("does not count an undone entry whose toast had lapsed first", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    useDawStore.getState().dropFeedbackUndo(toast()!.id);
    useDawStore.getState().dropFeedbackUndo(toast()!.id, true);
    headAt("h2");
    say("Cut", { undo: "h2", kind: "cut" });
    expect(toast()?.merged).toBeNull();
  });

  it("does not merge into a lapsed toast of another kind", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    useDawStore.getState().dropFeedbackUndo(toast()!.id);
    headAt("h2");
    say("Split", { undo: "h2", kind: "split" });
    expect(toast()?.merged).toBeNull();
  });

  it("does not fold an edit that has no Undo, an incoming action or a reverse", () => {
    headAt("h0");
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut", { kind: "cut" });
    expect(toast()?.merged).toBeNull();
    say("Cut", { undo: "h1", kind: "cut" });
    headAt("h1");
    say("Cut", {
      undo: "h2",
      kind: "cut",
      action: { label: "Cut all", run: () => {} },
    });
    expect(toast()?.merged).toBeNull();
    headAt("h2");
    say("Cut", { undo: "h3", kind: "cut" });
    headAt("h3");
    say("Cut", {
      undo: "h4",
      kind: "cut",
      reverse: { run: async () => true, done: "Done" },
    });
    expect(toast()?.merged).toBeNull();
  });

  it("folds splits and names them", () => {
    headAt("h0");
    say("Split at 0:04", { undo: "h1", kind: "split" });
    headAt("h1");
    say("Split at 0:09", { undo: "h2", kind: "split" });
    expect(toast()?.message).toBe("2 splits");
  });

  it("stops folding at 25 edits and starts a new toast", () => {
    headAt("h0");
    say("Cut", { undo: "e1", kind: "cut", droppedChapterTitles: ["old"] });
    for (let i = 2; i <= 25; i++) {
      headAt(`e${i - 1}`);
      say("Cut", { undo: `e${i}`, kind: "cut" });
    }
    expect(toast()?.merged?.entries).toHaveLength(25);
    headAt("e25");
    say("Cut", { undo: "e26", kind: "cut" });
    expect(toast()?.merged).toBeNull();
    expect(toast()?.message).toBe("Cut");
  });
});
