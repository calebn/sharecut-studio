import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addGlossaryEntry,
  NETWORK_ERROR_CODE,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "../api";
import {
  notifyHistoryUndone,
  notifyHistoryWentBack,
} from "../commands/historyUndoneHost";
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
  REMOVE_ALL_LABEL,
  REMOVE_LABEL,
  RETRY_LABEL,
  registerWordListUndoWatch,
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
  registerWordListUndoWatch();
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

  it("returns the failure copy as a refusal when the delete fails", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(new Error("down"));
    await offered();
    await pressAdd();
    expect(await toast()?.reverse?.run()).toBe(
      "Couldn't remove “Wazzu” from the word list. down",
    );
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

  it("offers again for every undo while the word is listed", () => {
    notifyHistoryUndone(PATH, HEAD);
    useDawStore.setState({ feedbackToast: null });
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
  });

  it("retires the offer when Redo brings the fix back", () => {
    setHead(BASE);
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
    setHead(HEAD);
    expect(toast()).toBeNull();
    setHead(BASE);
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
  });

  it("keeps an offer the person has not outlived while the head is undone", () => {
    notifyHistoryUndone(PATH, HEAD);
    setHead(BASE);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
  });

  it("posts nothing after Remove", async () => {
    notifyHistoryUndone(PATH, HEAD);
    await pressAdd();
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

describe("Add that outlives its fix", () => {
  beforeEach(() => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  });

  it("says the word stays listed when the fix was undone during Add", async () => {
    await offered();
    let finish: (value: never) => void = () => {};
    vi.mocked(addGlossaryEntry).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve as typeof finish;
      }),
    );
    setHead(HEAD);
    const adding = pressAdd();
    setHead(BASE);
    finish({
      added: true,
      already: false,
      entry: ENTRY,
      message: "ok",
    } as never);
    await adding;
    expect(toast()?.message).toBe(
      "Undid the fix. “Wazzu” stays in the word list",
    );
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
    expect(toast()?.message).not.toContain("Added");
    useDawStore.setState({ feedbackToast: null });
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
  });

  it("posts no Added toast and no link when the project changed during Add", async () => {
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
    useDawStore.setState({ projectEpoch: 3 });
    notifyHistoryUndone(PATH, HEAD);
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

  it("keeps a word removed by the History-undo toast settled", async () => {
    await offered();
    await pressAdd();
    notifyHistoryUndone(PATH, HEAD);
    await pressAdd();
    expect(toast()?.message).toBe("Removed “Wazzu” from the word list");
    expect(ask()).toBeNull();
  });

  it("unlinks the word so a History undo of the original fix posts no remove offer", async () => {
    await offered();
    await pressAdd();
    await removeWordFromList(scope(), ROW, {});
    useDawStore.setState({ feedbackToast: null });
    notifyHistoryUndone(PATH, HEAD);
    expect(toast()).toBeNull();
  });

  it("deletes by id, treats removed false as success and announces Removed with Undo", async () => {
    vi.mocked(removeGlossaryEntry).mockResolvedValue({
      removed: false,
      entry: null,
    });
    expect(await removeWordFromList(scope(), ROW, {})).toBe("removed");
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-1");
    expect(toast()?.message).toBe("Removed “Wazzu” from the word list");
    expect(toast()?.reverse?.undoAriaLabel).toBe(UNDO_REMOVE_NAME);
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

describe("Undo that is refused", () => {
  const removedToast = async () => {
    await removeWordFromList(scope(), ROW, {});
    return toast()?.reverse;
  };

  it.each([
    ["glossary_conflict", toastCopy("wordList.overridden", "Wazzu")],
    ["glossary_not_learnable", toastCopy("wordList.changed", "Wazzu")],
    ["glossary_full", toastCopy("wordList.full")],
    ["project_busy", toastCopy("wordList.busy", "Wazzu")],
  ])("answers a re-add refused with %s in mapped copy", async (code, copy) => {
    const reverse = await removedToast();
    vi.mocked(addGlossaryEntry).mockRejectedValue(apiError(code));
    const outcome = await reverse?.run();
    expect(outcome).toBe(copy);
    expect(String(outcome)).not.toContain("learned rules");
  });

  it("answers an Undo the server did not write for a hand-rule row as overridden", async () => {
    const reverse = await removedToast();
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: { ...ENTRY, added_at: "" },
      message: "already",
    });
    const seen: WordListChange[] = [];
    onWordListChanged(PATH, (change) => seen.push(change));
    expect(await reverse?.run()).toBe(
      toastCopy("wordList.overridden", "Wazzu"),
    );
    expect(seen).toEqual([]);
  });

  it("treats an Undo another window already wrote as success", async () => {
    const reverse = await removedToast();
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: ENTRY,
      message: "already",
    });
    const seen: WordListChange[] = [];
    onWordListChanged(PATH, (change) => seen.push(change));
    expect(await reverse?.run()).toBe(true);
    expect(seen).toEqual([{ kind: "added", entry: ENTRY }]);
  });

  it("answers an unmapped re-add failure with the not-added line, not a throw", async () => {
    const reverse = await removedToast();
    vi.mocked(addGlossaryEntry).mockRejectedValue(new Error("down"));
    expect(await reverse?.run()).toBe(
      toastCopy("wordList.notAdded", "Wazzu", "down"),
    );
  });

  it("answers an Added-toast Undo refused as busy with wordList.removeBusy", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
    vi.mocked(removeGlossaryEntry).mockRejectedValue(
      apiError("project_busy", 503),
    );
    const outcome = await toast()?.reverse?.run();
    expect(outcome).toBe(toastCopy("wordList.removeBusy", "Wazzu"));
    expect(String(outcome)).not.toContain("learned rules");
  });
});

describe("word list change events", () => {
  const seen: WordListChange[] = [];
  beforeEach(() => {
    seen.length = 0;
    onWordListChanged(PATH, (change) => seen.push(change));
  });

  it("fires on add, on already listed, on both Undos and on the view remove", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
    expect(seen).toEqual([{ kind: "added", entry: ENTRY }]);
    await toast()?.reverse?.run();
    expect(seen.at(-1)).toEqual({ kind: "removed", id: "entry-1" });
    await removeWordFromList(scope(), ROW, {});
    expect(seen.at(-1)).toEqual({ kind: "removed", id: "entry-1" });
    await toast()?.reverse?.run();
    expect(seen.at(-1)).toEqual({ kind: "added", entry: ENTRY });
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: ENTRY,
      message: "ok",
    });
    seen.length = 0;
    useDawStore.setState({ feedbackToast: null });
    forgetWordListOffersForTests();
    registerWordListUndoWatch();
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

  it("fires on the Remove-from-word-list path", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    await offered();
    await pressAdd();
    seen.length = 0;
    notifyHistoryUndone(PATH, HEAD);
    await pressAdd();
    expect(seen).toEqual([{ kind: "removed", id: "entry-1" }]);
  });

  it("stays quiet when a delete fails", async () => {
    vi.mocked(removeGlossaryEntry).mockRejectedValue(new Error("down"));
    await removeWordFromList(scope(), ROW, {});
    expect(seen).toEqual([]);
  });
});

describe("going back past fixes whose word was added", () => {
  const FIX_A = "fix-a" as HistoryEntryId;
  const FIX_B = "fix-b" as HistoryEntryId;
  const FIX_C = "fix-c" as HistoryEntryId;
  const TARGET = "target-0" as HistoryEntryId;
  const NEW_HEAD = "restored-9" as HistoryEntryId;
  const SECOND = {
    ...ENTRY,
    id: "entry-2",
    match: "kuber",
    replace: "Kubernetes",
  };

  const ids = [TARGET, FIX_A, FIX_B, FIX_C];
  const historyAt = (head: string, listed: readonly string[] = ids) => ({
    ...minimalProject().history,
    head_id: head as HistoryEntryId,
    entries: listed.map((id, index) => ({
      id: id as HistoryEntryId,
      index,
      label: id,
      current: id === head,
    })),
  });
  const showHistory = (head: string, listed?: readonly string[]) =>
    useDawStore.setState({
      project: { ...minimalProject(), history: historyAt(head, listed) },
    });

  async function addWord(fixHead: HistoryEntryId, entry = ENTRY) {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue({ ...YES, entry });
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: true,
      already: false,
      entry,
      message: "ok",
    });
    showHistory(fixHead);
    const pending = announceFix(
      "Text fixed",
      { undo: fixHead },
      askWordListOffer(wordFix(PATH, 3, entry.match, entry.replace)),
    );
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    await toast()?.action?.run();
    useDawStore.setState({ feedbackToast: null });
  }

  const wentBack = (from: HistoryEntryId, history = historyAt(from)) =>
    notifyHistoryWentBack(PATH, {
      targetEntryId: TARGET,
      fromHead: from,
      newHead: NEW_HEAD,
      label: "Intro",
      history,
    });

  it("says the word stays, keeps Undo for the go back and offers Remove", async () => {
    await addWord(FIX_A);
    wentBack(FIX_A);
    expect(toast()?.message).toBe(
      "Went back to \"Intro\". “Wazzu” stays in the word list",
    );
    expect(toast()?.undo).toBe(NEW_HEAD);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
    expect(removeGlossaryEntry).not.toHaveBeenCalled();
  });

  it("offers one Remove all for several linked fixes and removes each", async () => {
    await addWord(FIX_A);
    await addWord(FIX_B, SECOND);
    wentBack(FIX_B);
    expect(toast()?.message).toBe(
      "Went back to \"Intro\". 2 words stay in the word list",
    );
    expect(toast()?.action?.label).toBe(REMOVE_ALL_LABEL);
    await toast()?.action?.run();
    expect(removeGlossaryEntry).toHaveBeenCalledTimes(2);
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-1");
    expect(removeGlossaryEntry).toHaveBeenCalledWith(PATH, "entry-2");
    expect(toast()?.message).toBe("Removed 2 words from the word list");
  });

  it("re-adds every removed word with one Undo", async () => {
    await addWord(FIX_A);
    await addWord(FIX_B, SECOND);
    wentBack(FIX_B);
    await toast()?.action?.run();
    vi.mocked(addGlossaryEntry).mockClear();
    expect(await toast()?.reverse?.run()).toBe(true);
    expect(addGlossaryEntry).toHaveBeenCalledWith(PATH, "wazoo", "Wazzu");
    expect(addGlossaryEntry).toHaveBeenCalledWith(PATH, "kuber", "Kubernetes");
    expect(toast()?.reverse?.done).toBe("Added 2 words back to the word list");
  });

  it("keeps the failed words offered with Try again", async () => {
    await addWord(FIX_A);
    await addWord(FIX_B, SECOND);
    vi.mocked(removeGlossaryEntry).mockImplementation(async (_p, id) => {
      if (id === "entry-2") throw new Error("Disk full.");
      return { removed: true, entry: ENTRY };
    });
    wentBack(FIX_B);
    await toast()?.action?.run();
    expect(toast()?.message).toBe(
      "Couldn't remove 1 of 2 words from the word list.",
    );
    expect(toast()?.tone).toBe("error");
    expect(toast()?.action?.label).toBe(RETRY_LABEL);
  });

  it("removes one word and offers Undo that adds it back", async () => {
    await addWord(FIX_A);
    wentBack(FIX_A);
    await toast()?.action?.run();
    expect(toast()?.message).toBe("Removed “Wazzu” from the word list");
    expect(toast()?.reverse?.undoAriaLabel).toBe(UNDO_REMOVE_NAME);
  });

  it("posts nothing extra when no fix was linked", () => {
    showHistory(FIX_A);
    wentBack(FIX_A);
    expect(toast()).toBeNull();
  });

  it("does not offer a word whose fix sits before the target", async () => {
    await addWord(FIX_A);
    notifyHistoryWentBack(PATH, {
      targetEntryId: FIX_B,
      fromHead: FIX_C,
      newHead: NEW_HEAD,
      label: "Intro",
      history: historyAt(FIX_C),
    });
    expect(toast()).toBeNull();
  });

  it("does not offer a word whose fix was undone before going back", async () => {
    await addWord(FIX_B);
    wentBack(FIX_A, historyAt(FIX_A));
    expect(toast()).toBeNull();
  });

  it("does not offer a word somebody else added", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    vi.mocked(addGlossaryEntry).mockResolvedValue({
      added: false,
      already: true,
      entry: ENTRY,
      message: "already",
    });
    showHistory(FIX_A);
    const pending = announceFix(
      "Text fixed",
      { undo: FIX_A },
      askWordListOffer(fix()),
    );
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    await toast()?.action?.run();
    useDawStore.setState({ feedbackToast: null });
    wentBack(FIX_A);
    expect(toast()).toBeNull();
  });

  it("drops the offer when the head moves again", async () => {
    await addWord(FIX_A);
    wentBack(FIX_A);
    showHistory(NEW_HEAD, [...ids, NEW_HEAD]);
    expect(toast()?.action?.label).toBe(REMOVE_LABEL);
    showHistory("edit-after", [...ids, NEW_HEAD, "edit-after"]);
    expect(toast()).toBeNull();
  });

  it("forgets the link once the word was removed in the list", async () => {
    await addWord(FIX_A);
    await removeWordFromList(
      { projectPath: PATH, projectEpoch: 3 },
      { ...ENTRY, scope: "episode" } as never,
      {},
    );
    useDawStore.setState({ feedbackToast: null });
    wentBack(FIX_A);
    expect(toast()).toBeNull();
  });

  it("says nothing after the project changed", async () => {
    await addWord(FIX_A);
    useDawStore.setState({ projectEpoch: 4 });
    wentBack(FIX_A);
    expect(toast()).toBeNull();
  });

  it("says nothing for a project that was not the one fixed", async () => {
    await addWord(FIX_A);
    notifyHistoryWentBack("/tmp/other", {
      targetEntryId: TARGET,
      fromHead: FIX_A,
      newHead: NEW_HEAD,
      label: "Intro",
      history: historyAt(FIX_A),
    });
    expect(toast()).toBeNull();
  });
});

describe("going back as a guest", () => {
  it("offers no word list change for a project that is not the host's", async () => {
    expect(
      askWordListOffer(wordFix("share:abc", 3, "wazoo", "Wazzu")),
    ).toBeNull();
    notifyHistoryWentBack("share:abc", {
      targetEntryId: "t" as HistoryEntryId,
      fromHead: "f" as HistoryEntryId,
      newHead: "n" as HistoryEntryId,
      label: "Intro",
      history: null,
    });
    expect(toast()).toBeNull();
  });
});
