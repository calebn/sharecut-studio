import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addGlossaryEntry,
  NETWORK_ERROR_CODE,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { resetFeedbackRepeatForTests } from "../state/uiSlice";
import { minimalProject } from "../test/fixtures";
import type { GlossarySuggestionResponse } from "../types/api.generated";
import type { HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { onWordListChanged, type WordListChange } from "./wordListChanged";
import {
  ADD_LABEL,
  announceFix,
  askWordListOffer,
  forgetWordListOffersForTests,
  OFFER_WAIT_MS,
  RETRY_LABEL,
  removeWordFromList,
  UNDO_ADD_NAME,
  UNDO_REMOVE_NAME,
  wordFix,
} from "./wordListOffer";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  suggestGlossaryEntry: vi.fn(),
  addGlossaryEntry: vi.fn(),
  removeGlossaryEntry: vi.fn(),
}));

const PATH = "/tmp/ep";
const HEAD = "head-1" as HistoryEntryId;
const ENTRY = {
  id: "entry-1",
  match: "wazoo",
  replace: "Wazzu",
  match_type: "word" as const,
  scope: "episode" as const,
  added_at: "2026-01-01T00:00:00Z",
};
const YES: GlossarySuggestionResponse = {
  suggest: true,
  reason: null,
  already: false,
  entry: ENTRY,
  occurrences: 2,
  scope: "episode",
};
const REASONS = [
  "unchanged",
  "case_or_punctuation_only",
  "no_letters",
  "too_long",
  "expands_itself",
  "common_word",
  "preserved",
  "already",
  "conflict",
  "list_full",
] as const;

const BASE = "base-0" as HistoryEntryId;
const ADDED = "added-2" as HistoryEntryId;
const REMOVED = "removed-3" as HistoryEntryId;
const setHead = (head: string) =>
  useDawStore.setState({
    project: {
      ...minimalProject(),
      history: {
        ...minimalProject().history,
        head_id: head as HistoryEntryId,
        groups: [{ kind: "mutation", before_id: BASE, after_id: HEAD }],
      },
    },
  });

const fix = () => wordFix(PATH, 3, "wazoo", "Wazzu");
const toast = () => useDawStore.getState().feedbackToast;
const ask = () => askWordListOffer(fix());
const fixed = (message = "Text fixed: Wazzu") =>
  announceFix(message, { undo: HEAD }, ask());

async function offered() {
  const pending = announceFix("Text fixed: Wazzu", { undo: HEAD }, ask());
  await vi.advanceTimersByTimeAsync(0);
  await pending;
  return toast();
}

async function pressAdd() {
  await toast()?.action?.run();
}

beforeEach(() => {
  vi.useFakeTimers();
  forgetWordListOffersForTests();
  resetFeedbackRepeatForTests();
  useDawStore.setState({
    projectPath: PATH,
    projectEpoch: 3,
    feedbackToast: null,
    project: null,
  });
  vi.mocked(suggestGlossaryEntry)
    .mockReset()
    .mockResolvedValue({ ...YES, suggest: false, reason: "common_word" });
  vi.mocked(addGlossaryEntry).mockReset().mockResolvedValue({
    added: true,
    already: false,
    entry: ENTRY,
    message: "ok",
    history_head_id: ADDED,
  });
  vi.mocked(removeGlossaryEntry).mockReset().mockResolvedValue({
    removed: true,
    entry: ENTRY,
    history_head_id: REMOVED,
  });
});

afterEach(() => vi.useRealTimers());

describe("when no offer is asked", () => {
  it.each([
    ["a share guest", wordFix("share:abc", 3, "wazoo", "Wazzu")],
    ["a recording guest", wordFix("record:abc", 3, "wazoo", "Wazzu")],
    ["the same words", wordFix(PATH, 3, " Wazzu ", "Wazzu")],
    ["an empty heard side", wordFix(PATH, 3, "  ", "Wazzu")],
    ["an empty corrected side", wordFix(PATH, 3, "wazoo", "")],
    ["a long heard side", wordFix(PATH, 3, "a".repeat(201), "Wazzu")],
    ["a long corrected side", wordFix(PATH, 3, "wazoo", "a".repeat(201))],
    ["no fix", null],
  ])("returns null for %s and sends no request", (_name, words) => {
    expect(askWordListOffer(words)).toBeNull();
    expect(suggestGlossaryEntry).not.toHaveBeenCalled();
  });

  it("asks the server with the trimmed pair", () => {
    askWordListOffer(wordFix(PATH, 3, " wazoo ", " Wazzu "));
    expect(suggestGlossaryEntry).toHaveBeenCalledWith(
      PATH,
      "wazoo",
      "Wazzu",
      expect.any(AbortSignal),
    );
  });
});

describe("what the server says", () => {
  it.each(REASONS)("stays plain when the reason is %s", async (reason) => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue({
      ...YES,
      suggest: false,
      reason,
    });
    const shown = await offered();
    expect(shown?.message).toBe("Text fixed: Wazzu");
    expect(shown?.action).toBeNull();
  });

  it.each([
    ["rejects", () => Promise.reject(new Error("down"))],
    [
      "answers 503",
      () => Promise.reject(new ApiError("busy", "project_busy", 503)),
    ],
  ])("stays plain and unsettled when suggest %s", async (_name, answer) => {
    vi.mocked(suggestGlossaryEntry).mockImplementation(answer);
    expect((await offered())?.action).toBeNull();
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    expect(ask()).not.toBeNull();
  });

  it("settles the pair when the server says it is already listed", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue({
      ...YES,
      suggest: false,
      reason: "already",
      already: true,
    });
    await offered();
    vi.mocked(suggestGlossaryEntry).mockClear();
    expect(ask()).toBeNull();
    expect(suggestGlossaryEntry).not.toHaveBeenCalled();
  });

  it("does not offer an entry the person settled under other words", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
    const other = askWordListOffer(wordFix(PATH, 3, "wazoo too", "Wazzu"));
    expect(other).not.toBeNull();
    expect(await other?.ready()).toBeNull();
  });
});

describe("latency", () => {
  it("announces at once with Add when suggest answered before the fix", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    const offer = ask();
    await vi.advanceTimersByTimeAsync(0);
    const returned = announceFix("Text fixed: Wazzu", { undo: HEAD }, offer);
    expect(returned).toBeUndefined();
    expect(toast()?.action?.label).toBe(ADD_LABEL);
  });

  it("attaches Add when suggest answers inside the wait", async () => {
    let answer: (reply: GlossarySuggestionResponse) => void = () => {};
    vi.mocked(suggestGlossaryEntry).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const pending = fixed();
    expect(toast()).toBeNull();
    await vi.advanceTimersByTimeAsync(200);
    answer(YES);
    await pending;
    expect(toast()?.action?.label).toBe(ADD_LABEL);
    expect(toast()?.message).toBe("Text fixed: Wazzu");
  });

  it("announces plain after the wait and never attaches late", async () => {
    let signal: AbortSignal | undefined;
    let answer: (reply: GlossarySuggestionResponse) => void = () => {};
    vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
      signal = args[3];
      return new Promise((resolve) => {
        answer = resolve;
      });
    });
    const pending = fixed();
    await vi.advanceTimersByTimeAsync(OFFER_WAIT_MS + 100);
    await pending;
    expect(toast()?.action).toBeNull();
    expect(signal?.aborted).toBe(true);
    const id = toast()?.id;
    answer(YES);
    await vi.advanceTimersByTimeAsync(1000);
    expect(toast()?.id).toBe(id);
    expect(toast()?.action).toBeNull();
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    expect(ask()).not.toBeNull();
  });

  it("cancels the request and announces plain when the head is null", async () => {
    let signal: AbortSignal | undefined;
    vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
      signal = args[3];
      return new Promise(() => {});
    });
    const returned = announceFix("Text fixed: Wazzu", { undo: null }, ask());
    expect(returned).toBeUndefined();
    expect(toast()?.action).toBeNull();
    expect(signal?.aborted).toBe(true);
  });

  it("announces plain with no offer at all", () => {
    void announceFix("Text fixed: Wazzu", { undo: HEAD }, null);
    expect(toast()?.message).toBe("Text fixed: Wazzu");
    expect(toast()?.action).toBeNull();
  });

  it("cancel aborts a request nobody waits on", () => {
    let signal: AbortSignal | undefined;
    vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
      signal = args[3];
      return new Promise(() => {});
    });
    ask()?.cancel();
    expect(signal?.aborted).toBe(true);
  });

  it("announces nothing when the project changed while it waited", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    const pending = fixed();
    useDawStore.setState({ projectEpoch: 4 });
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    expect(toast()).toBeNull();
  });
});

describe("a fix that waited while the screen moved on", () => {
  beforeEach(() => {
    vi.mocked(suggestGlossaryEntry).mockReturnValue(new Promise(() => {}));
    setHead(HEAD);
  });

  const waitOut = async (pending: void | Promise<void>) => {
    await vi.advanceTimersByTimeAsync(OFFER_WAIT_MS + 10);
    await pending;
  };

  it("only speaks the fix when another head or toast took over", async () => {
    const pending = fixed();
    setHead("other");
    useDawStore.getState().announceStatus("Something else");
    const shown = toast()?.id;
    await waitOut(pending);
    expect(toast()?.id).toBe(shown);
    expect(toast()?.message).toBe("Something else");
    expect(useDawStore.getState().statusAnnouncement).toBe("Text fixed: Wazzu");
    expect(toast()?.action).toBeNull();
  });

  it("announces nothing when the project changed", async () => {
    const pending = fixed();
    useDawStore.setState({ projectPath: "/tmp/other" });
    await waitOut(pending);
    expect(toast()).toBeNull();
  });

  it("posts the toast when the store reaches the fix head", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    setHead("older");
    const pending = fixed();
    setHead(HEAD);
    await waitOut(pending);
    expect(toast()?.message).toBe("Text fixed: Wazzu");
    expect(toast()?.action?.label).toBe(ADD_LABEL);
  });

  it("posts no toast when the fix was undone meanwhile", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    const pending = fixed();
    setHead(BASE);
    await waitOut(pending);
    expect(toast()).toBeNull();
  });

  it("is not demoted by a status line that shows no toast", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    const pending = fixed();
    useDawStore.getState().announceStatus("Quiet", { toast: false });
    await waitOut(pending);
    expect(toast()?.action?.label).toBe(ADD_LABEL);
  });
});

describe("a newer fix", () => {
  it("settles an older wait plain at once", async () => {
    vi.mocked(suggestGlossaryEntry).mockReturnValue(new Promise(() => {}));
    const older = ask();
    const waiting = older?.ready();
    askWordListOffer(wordFix(PATH, 3, "pie torch", "PyTorch"));
    await expect(waiting).resolves.toBeNull();
  });

  it("displaces a shown offer without settling its pair", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    useDawStore.getState().announceStatus("Text fixed: Ada");
    await vi.advanceTimersByTimeAsync(0);
    useDawStore.getState().dismissFeedbackToast(toast()?.id ?? 0);
    expect(ask()).not.toBeNull();
  });
});

describe("how an offer ends", () => {
  beforeEach(() => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  });

  it("settles the pair when the toast is dismissed", async () => {
    await offered();
    useDawStore.getState().dismissFeedbackToast(toast()?.id ?? 0);
    expect(ask()).toBeNull();
  });

  it("does not settle when the fix is undone and the offer withdrawn", async () => {
    await offered();
    useDawStore.getState().dropFeedbackUndo(toast()?.id ?? 0, true);
    expect(toast()?.action).toBeNull();
    useDawStore.getState().dismissFeedbackToast(toast()?.id ?? 0);
    expect(ask()).not.toBeNull();
  });

  it("does not settle when the project changed", async () => {
    await offered();
    useDawStore.setState({ projectEpoch: 9 });
    useDawStore.setState({ feedbackToast: null, projectEpoch: 3 });
    expect(ask()).not.toBeNull();
  });
});

describe("Add", () => {
  beforeEach(() => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  });

  it("adds, says what was added with the learned spelling, and offers Undo", async () => {
    await offered();
    await pressAdd();
    expect(addGlossaryEntry).toHaveBeenCalledWith(PATH, "wazoo", "Wazzu");
    expect(toast()?.message).toBe("Added “Wazzu” to this episode's word list");
    expect(toast()?.undo).toBe(ADDED);
    expect(toast()?.undoAriaLabel).toBe(UNDO_ADD_NAME);
    expect(toast()?.reverse).toBeNull();
    expect(ask()).toBeNull();
  });

  it("posts one add for a double press", async () => {
    await offered();
    const action = toast()?.action;
    await Promise.all([action?.run(), action?.run()]);
    expect(addGlossaryEntry).toHaveBeenCalledTimes(1);
  });

  it("says it is already listed with no Undo when another tab added it first", async () => {
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: ENTRY,
      message: "already",
    });
    await offered();
    await pressAdd();
    expect(toast()?.message).toBe(
      "“Wazzu” is already in this episode's word list",
    );
    expect(toast()?.undo).toBeNull();
    expect(ask()).toBeNull();
  });

  it.each([
    [
      new ApiError("x", "glossary_not_learnable", 422),
      "Couldn't add “Wazzu”: the word list changed. Nothing was added.",
      false,
    ],
    [
      new ApiError("x", "glossary_conflict", 409),
      "Couldn't add “Wazzu”: the word list changed. Nothing was added.",
      false,
    ],
    [
      new ApiError("x", "glossary_full", 409),
      "Couldn't add it: the word list is full (200 words). Nothing was added.",
      false,
    ],
    [
      new ApiError("x", "project_busy", 503),
      "Couldn't add “Wazzu” yet: the episode is busy.",
      true,
    ],
    [
      new ApiError("Couldn't reach the server.", "network_error"),
      "Couldn't add “Wazzu” to the word list. Couldn't reach the server.",
      true,
    ],
    [
      new ApiError("Disk full.", "other", 500),
      "Couldn't add “Wazzu” to the word list. Disk full.",
      false,
    ],
  ])("turns %o into its copy", async (failure, text, retry) => {
    vi.mocked(addGlossaryEntry).mockRejectedValue(failure);
    await offered();
    await pressAdd();
    expect(toast()?.message).toBe(text);
    expect(toast()?.tone).toBe("error");
    expect(toast()?.undo).toBeNull();
    expect(toast()?.action?.label ?? null).toBe(retry ? RETRY_LABEL : null);
    expect(ask()).not.toBeNull();
  });

  it("tries again from the failure toast", async () => {
    vi.mocked(addGlossaryEntry).mockRejectedValueOnce(
      new ApiError("x", "project_busy", 503),
    );
    await offered();
    await pressAdd();
    await pressAdd();
    expect(addGlossaryEntry).toHaveBeenCalledTimes(2);
    expect(toast()?.message).toBe("Added “Wazzu” to this episode's word list");
  });

  it("asks to reopen the episode when the project changed before the call", async () => {
    await offered();
    useDawStore.setState({ projectEpoch: 4, feedbackToast: toast() });
    await pressAdd();
    expect(addGlossaryEntry).not.toHaveBeenCalled();
    expect(toast()?.message).toBe(
      "Open the episode again to change its word list.",
    );
  });

  it("shows the learned spelling, not the typed phrase", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue({
      ...YES,
      entry: { ...ENTRY, match: "pie torch", replace: "PyTorch" },
    });
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: true,
      already: false,
      entry: { ...ENTRY, match: "pie torch", replace: "PyTorch" },
      message: "ok",
    });
    const pending = announceFix(
      "Text fixed: PyTorch is",
      { undo: HEAD },
      askWordListOffer(wordFix(PATH, 3, "pie torch is", "PyTorch is")),
    );
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    await pressAdd();
    expect(toast()?.message).toBe(
      "Added “PyTorch” to this episode's word list",
    );
  });

  it("posts no Added toast when the project changed during Add", async () => {
    await offered();
    let finish: (value: never) => void = () => {};
    vi.mocked(addGlossaryEntry).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve as typeof finish;
      }),
    );
    const adding = pressAdd();
    useDawStore.setState({ projectEpoch: 8, feedbackToast: null });
    finish({
      added: true,
      already: false,
      entry: ENTRY,
      message: "ok",
    } as never);
    await adding;
    expect(toast()).toBeNull();
  });
});

describe("aborting suggests nobody needs", () => {
  const capture = () => {
    const signals: AbortSignal[] = [];
    vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
      signals.push(args[3] as AbortSignal);
      return new Promise(() => {});
    });
    return signals;
  };

  it("aborts the older request once a newer fix is asked", async () => {
    const signals = capture();
    const older = ask();
    const waiting = older?.ready();
    askWordListOffer(wordFix(PATH, 3, "pie torch", "PyTorch"));
    await expect(waiting).resolves.toBeNull();
    expect(signals[0]?.aborted).toBe(true);
    expect(signals[1]?.aborted).toBe(false);
  });

  it("aborts when the project changed before the answer", () => {
    const signals = capture();
    const offer = ask();
    useDawStore.setState({ projectEpoch: 9 });
    expect(offer?.take()).toBeNull();
    expect(signals[0]?.aborted).toBe(true);
  });
});

const ROW = { ...ENTRY, active: true };
const SERVER_TEXT = "learned rules are full";
const scope = () => ({ projectPath: PATH, projectEpoch: 3 });
const apiError = (code: string, status = 409) =>
  new ApiError(SERVER_TEXT, code, status);

describe("removing a word from the Prepare list", () => {
  beforeEach(() => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  });

  it("offers the same pair again after a view remove of a word added from the toast", async () => {
    await offered();
    await pressAdd();
    useDawStore.setState({ feedbackToast: null });
    expect(ask()).toBeNull();
    expect(await removeWordFromList(scope(), ROW, {})).toBe("removed");
    vi.mocked(suggestGlossaryEntry).mockClear();
    expect(ask()).not.toBeNull();
    expect(suggestGlossaryEntry).toHaveBeenCalledTimes(1);
  });

  it("deletes by id, treats removed false as success and announces Removed with Undo", async () => {
    vi.mocked(removeGlossaryEntry).mockResolvedValue({
      removed: false,
      entry: null,
      history_head_id: null,
    });
    expect(await removeWordFromList(scope(), ROW, {})).toBe("removed");
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-1");
    expect(toast()?.message).toBe("Removed “Wazzu” from the word list");
    expect(toast()?.undo).toBeNull();
  });

  it("offers History Undo of the removal", async () => {
    await removeWordFromList(scope(), ROW, {});
    expect(toast()?.undo).toBe(REMOVED);
    expect(toast()?.undoAriaLabel).toBe(UNDO_REMOVE_NAME);
  });

  it("hands the focus resolver to the toast", async () => {
    const returnFocus = () => null;
    await removeWordFromList(scope(), ROW, { returnFocus });
    expect(toast()?.returnFocus).toBe(returnFocus);
  });

  it("reports a failed delete with Try again on a network error", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(
      new ApiError("offline", NETWORK_ERROR_CODE),
    );
    expect(await removeWordFromList(scope(), ROW, {})).toBe("failed");
    expect(toast()?.tone).toBe("error");
    expect(toast()?.action?.label).toBe(RETRY_LABEL);
  });

  it("says the episode is busy in mapped copy, never the server text", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(
      apiError("project_busy", 503),
    );
    expect(await removeWordFromList(scope(), ROW, {})).toBe("failed");
    expect(toast()?.message).toBe(toastCopy("wordList.removeBusy", "Wazzu"));
    expect(toast()?.message).not.toContain(SERVER_TEXT);
    expect(toast()?.action?.label).toBe(RETRY_LABEL);
  });

  it("is stale when the project changed", async () => {
    useDawStore.setState({ projectEpoch: 9 });
    expect(await removeWordFromList(scope(), ROW, {})).toBe("stale");
    expect(removeGlossaryEntry).not.toHaveBeenCalled();
    expect(toast()?.message).toBe(toastCopy("wordList.reopen"));
  });
});

describe("word list change events", () => {
  const seen: WordListChange[] = [];
  beforeEach(() => {
    seen.length = 0;
    onWordListChanged(PATH, (change) => seen.push(change));
  });

  it("fires on add, on already listed and on the view remove", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
    expect(seen).toEqual([{ kind: "added", entry: ENTRY }]);
    await removeWordFromList(scope(), ROW, {});
    expect(seen.at(-1)).toEqual({ kind: "removed", id: "entry-1" });
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: ENTRY,
      message: "ok",
    });
    useDawStore.setState({ feedbackToast: null });
    forgetWordListOffersForTests();
    seen.length = 0;
    onWordListChanged(PATH, (change) => seen.push(change));
    await offered();
    await pressAdd();
    expect(seen).toEqual([{ kind: "added", entry: ENTRY }]);
  });

  it("stays quiet when already listed is backed only by a hand rule", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: { ...ENTRY, added_at: "" },
      message: "ok",
    });
    await offered();
    await pressAdd();
    expect(seen).toEqual([]);
  });

  it("stays quiet when a delete fails", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(new Error("down"));
    await removeWordFromList(scope(), ROW, {});
    expect(seen).toEqual([]);
  });
});
