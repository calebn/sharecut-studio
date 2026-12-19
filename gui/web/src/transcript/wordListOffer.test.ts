import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addGlossaryEntry,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "../api";
import { notifyHistoryUndone } from "../commands/historyUndoneHost";
import { useDawStore } from "../state/dawStore";
import { resetFeedbackRepeatForTests } from "../state/uiSlice";
import type { GlossarySuggestionResponse } from "../types/api.generated";
import type { HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import {
  ADD_LABEL,
  announceFix,
  askWordListOffer,
  forgetWordListOffersForTests,
  OFFER_WAIT_MS,
  REMOVE_LABEL,
  RETRY_LABEL,
  registerWordListUndoWatch,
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
  registerWordListUndoWatch();
  resetFeedbackRepeatForTests();
  useDawStore.setState({
    projectPath: PATH,
    projectEpoch: 3,
    feedbackToast: null,
  });
  vi.mocked(suggestGlossaryEntry)
    .mockReset()
    .mockResolvedValue({ ...YES, suggest: false, reason: "common_word" });
  vi.mocked(addGlossaryEntry).mockReset().mockResolvedValue({
    added: true,
    already: false,
    entry: ENTRY,
    message: "ok",
  });
  vi.mocked(removeGlossaryEntry)
    .mockReset()
    .mockResolvedValue({ removed: true, entry: ENTRY });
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

  it("announces plain when the project changed while it waited", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    const pending = fixed();
    useDawStore.setState({ projectEpoch: 4 });
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    expect(toast()?.action).toBeNull();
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
    expect(toast()?.reverse?.undoAriaLabel).toBe(UNDO_ADD_NAME);
    expect(toast()?.undo).toBeNull();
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
    expect(toast()?.reverse).toBeNull();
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

  it("deletes the entry id on Undo and says it was removed", async () => {
    await offered();
    await pressAdd();
    const reverse = toast()?.reverse;
    expect(await reverse?.run()).toBe(true);
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-1");
    expect(reverse?.done).toBe("Removed “Wazzu” from the word list");
    expect(ask()).toBeNull();
  });

  it("treats removed false as done", async () => {
    vi.mocked(removeGlossaryEntry).mockResolvedValue({
      removed: false,
      entry: null,
    });
    await offered();
    await pressAdd();
    expect(await toast()?.reverse?.run()).toBe(true);
  });

  it("returns false from Undo when the project changed", async () => {
    await offered();
    await pressAdd();
    const reverse = toast()?.reverse;
    useDawStore.setState({ projectEpoch: 8 });
    expect(await reverse?.run()).toBe(false);
    expect(removeGlossaryEntry).not.toHaveBeenCalled();
  });

  it("lets a failed delete reach the toast's own failure copy", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(new Error("down"));
    await offered();
    await pressAdd();
    await expect(toast()?.reverse?.run()).rejects.toThrow("down");
  });
});

describe("undoing a fix whose word was added", () => {
  beforeEach(async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
  });

  it("offers to remove the word and never removes it by itself", async () => {
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()?.message).toBe(
      "Undid the fix. “Wazzu” stays in the word list",
    );
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
    expect(removeGlossaryEntry).not.toHaveBeenCalled();
  });

  it("removes on Remove and offers an Undo that adds it back", async () => {
    notifyHistoryUndone(PATH, HEAD);
    await pressAdd();
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-1");
    expect(toast()?.message).toBe("Removed “Wazzu” from the word list");
    expect(toast()?.reverse?.undoAriaLabel).toBe(UNDO_REMOVE_NAME);
    vi.mocked(addGlossaryEntry).mockClear();
    expect(await toast()?.reverse?.run()).toBe(true);
    expect(addGlossaryEntry).toHaveBeenCalledWith(PATH, "wazoo", "Wazzu");
    expect(toast()?.reverse?.done).toBe("Added “Wazzu” back to the word list");
  });

  it("says why when the removal fails", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(new Error("Disk full."));
    notifyHistoryUndone(PATH, HEAD);
    await pressAdd();
    expect(toast()?.message).toBe(
      "Couldn't remove “Wazzu” from the word list. Disk full.",
    );
    expect(toast()?.tone).toBe("error");
  });

  it("offers once per fix", () => {
    notifyHistoryUndone(PATH, HEAD);
    useDawStore.setState({ feedbackToast: null });
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()).toBeNull();
  });

  it("stays silent for a head it did not add a word for", () => {
    notifyHistoryUndone(PATH, "other" as HistoryEntryId);
    expect(toast()?.message).toBe("Added “Wazzu” to this episode's word list");
  });

  it("forgets the link once the add is undone", async () => {
    await toast()?.reverse?.run();
    useDawStore.setState({ feedbackToast: null });
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()).toBeNull();
  });
});
