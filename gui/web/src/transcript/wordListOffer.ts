import {
  addGlossaryEntry,
  isHostProjectKey,
  NETWORK_ERROR_CODE,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "../api";
import {
  type HistoryWentBack,
  registerHistoryUndone,
  registerHistoryWentBack,
} from "../commands/historyUndoneHost";
import { shortWords } from "../stage/edit/script/cutToast";
import { useDawStore } from "../state/dawStore";
import type { AnnounceOptions, ToastAction } from "../state/types";
import type {
  GlossaryEntryResponse,
  GlossaryListEntryResponse,
  GlossarySuggestionResponse,
} from "../types/api.generated";
import type { HistoryEntryId } from "../types/project";
import { ApiError, errorMessage } from "../utils/apiError";
import { entriesBetween, entryPlace } from "../utils/entryUndone";
import { toastCopy } from "../utils/toastCatalog";
import {
  notifyWordListChanged,
  resetWordListChangedForTests,
} from "./wordListChanged";

export const OFFER_WAIT_MS = 300;
export const ADD_LABEL = "Add to word list";
export const REMOVE_LABEL = "Remove from word list";
export const REMOVE_ALL_LABEL = "Remove all from word list";
export const UNDO_ADD_NAME = "Undo add to word list";
export const UNDO_REMOVE_NAME = "Undo remove from word list";
export const RETRY_LABEL = "Try again";

const MAX_SIDE = 200;

type WordFix = {
  projectPath: string;
  projectEpoch: number;
  heard: string;
  corrected: string;
};

export const wordFix = (
  projectPath: string,
  projectEpoch: number,
  heard: string,
  corrected: string,
): WordFix => ({ projectPath, projectEpoch, heard, corrected });

type Scope = Pick<WordFix, "projectPath" | "projectEpoch">;
type FixOptions = AnnounceOptions & { undo: HistoryEntryId | null };

type OfferReady = {
  fix: WordFix;
  entry: GlossaryEntryResponse;
  actionFor(
    undo: HistoryEntryId,
    returnFocus?: AnnounceOptions["returnFocus"],
  ): ToastAction;
};

type PendingOffer = {
  take(): OfferReady | null | undefined;
  ready(waitMs?: number): Promise<OfferReady | null>;
  cancel(): void;
};

type Link = {
  epoch: number;
  entry: GlossaryEntryResponse;
  heard: string;
  corrected: string;
};

type Offered = {
  fix: WordFix;
  entry: GlossaryEntryResponse;
  undo: HistoryEntryId;
  returnFocus: AnnounceOptions["returnFocus"];
};

const settled = new Map<string, Set<string>>();
const settledWith = new Map<string, Map<string, Set<string>>>();
const links = new Map<string, Map<HistoryEntryId, Link>>();
let seq = 0;
let release: (() => void) | null = null;
let unwatch: (() => void) | null = null;

const pairKey = (fix: WordFix) => `${fix.heard}\u0000${fix.corrected}`;

const isPairKey = (key: string) => key.includes("\u0000");

function settle(projectPath: string, keys: readonly string[]): void {
  const known = settled.get(projectPath) ?? new Set<string>();
  for (const key of keys) known.add(key);
  settled.set(projectPath, known);
  const pairs = keys.filter(isPairKey);
  if (pairs.length === 0) return;
  const together =
    settledWith.get(projectPath) ?? new Map<string, Set<string>>();
  for (const id of keys.filter((key) => !isPairKey(key))) {
    const bound = together.get(id) ?? new Set<string>();
    for (const pair of pairs) bound.add(pair);
    together.set(id, bound);
  }
  settledWith.set(projectPath, together);
}

function unsettle(projectPath: string, entryId: string): void {
  const known = settled.get(projectPath);
  const together = settledWith.get(projectPath);
  if (!known) return;
  const pairs = new Set(together?.get(entryId) ?? []);
  known.delete(entryId);
  for (const [id, bound] of together ?? []) {
    if (id !== entryId && ![...pairs].some((pair) => bound.has(pair))) continue;
    known.delete(id);
    together?.delete(id);
  }
  for (const pair of pairs) known.delete(pair);
  together?.delete(entryId);
}

const isSettled = (projectPath: string, key: string) =>
  settled.get(projectPath)?.has(key) === true;

function isCurrent(scope: Scope): boolean {
  const live = useDawStore.getState();
  return (
    live.projectPath === scope.projectPath &&
    live.projectEpoch === scope.projectEpoch
  );
}

function announce(text: string, options?: AnnounceOptions): void {
  useDawStore.getState().announceStatus(text, options);
}

function announceError(text: string, options?: AnnounceOptions): void {
  useDawStore.getState().announceStatus(text, { ...options, tone: "error" });
}

function once(label: string, work: () => Promise<void>): ToastAction {
  let running = false;
  return {
    label,
    run: async () => {
      if (running) return;
      running = true;
      try {
        await work();
      } finally {
        running = false;
      }
    },
  };
}

function link(projectPath: string, head: HistoryEntryId, value: Link): void {
  const byHead = links.get(projectPath) ?? new Map<HistoryEntryId, Link>();
  byHead.set(head, value);
  links.set(projectPath, byHead);
}

function unlink(projectPath: string, entryId: string): void {
  for (const [head, value] of links.get(projectPath) ?? [])
    if (value.entry.id === entryId) links.get(projectPath)?.delete(head);
}

const NO_RETRY: ToastAction = { label: RETRY_LABEL, run: async () => {} };

type Removal = "removed" | "failed" | "stale";

type RemoveOptions = {
  settle: boolean;
  returnFocus?: AnnounceOptions["returnFocus"];
};

function overridden(word: string): string {
  document.querySelector<HTMLElement>("[data-word-list] h3")?.focus();
  return toastCopy("wordList.overridden", word);
}

function removeFailure(error: unknown, word: string, retry: ToastAction) {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "project_busy")
    return { text: toastCopy("wordList.removeBusy", word), action: retry };
  const text = toastCopy("wordList.notRemoved", word, errorMessage(error));
  return code === NETWORK_ERROR_CODE ? { text, action: retry } : { text };
}

async function addBack(
  scope: Scope,
  re: { heard: string; corrected: string },
  word: string,
): Promise<boolean | string> {
  if (!isCurrent(scope)) return false;
  try {
    const reply = await addGlossaryEntry(
      scope.projectPath,
      re.heard,
      re.corrected,
    );
    if (!reply.added && !reply.entry.added_at) return overridden(word);
    notifyWordListChanged(scope.projectPath, {
      kind: "added",
      entry: reply.entry,
    });
    return true;
  } catch (error) {
    if (error instanceof ApiError && error.code === "glossary_conflict")
      return overridden(word);
    return addFailure(error, word, NO_RETRY).text;
  }
}

async function deleteListed(
  scope: Scope,
  entry: Pick<GlossaryEntryResponse, "id">,
  settleIt: boolean,
): Promise<void> {
  await removeGlossaryEntry(scope.projectPath, entry.id);
  if (!isCurrent(scope)) return;
  unlink(scope.projectPath, entry.id);
  if (settleIt) settle(scope.projectPath, [entry.id]);
  else unsettle(scope.projectPath, entry.id);
  notifyWordListChanged(scope.projectPath, { kind: "removed", id: entry.id });
}

async function removeAndAnnounce(
  scope: Scope,
  entry: Pick<GlossaryEntryResponse, "id" | "replace">,
  re: { heard: string; corrected: string },
  options: RemoveOptions,
): Promise<Removal> {
  const word = shortWords(entry.replace);
  if (!isCurrent(scope)) {
    announceError(toastCopy("wordList.reopen"));
    return "stale";
  }
  try {
    await deleteListed(scope, entry, options.settle);
  } catch (error) {
    if (!isCurrent(scope)) return "stale";
    const failure = removeFailure(
      error,
      word,
      once(RETRY_LABEL, async () => {
        await removeAndAnnounce(scope, entry, re, options);
      }),
    );
    announceError(failure.text, { action: failure.action });
    return "failed";
  }
  if (!isCurrent(scope)) return "stale";
  announce(toastCopy("wordList.removed", word), {
    returnFocus: options.returnFocus,
    reverse: {
      run: () => addBack(scope, re, word),
      done: toastCopy("wordList.readded", word),
      undoAriaLabel: UNDO_REMOVE_NAME,
    },
  });
  return "removed";
}

async function removeMany(scope: Scope, found: readonly Link[]): Promise<void> {
  if (found.length === 1) {
    const [only] = found;
    await removeAndAnnounce(scope, only!.entry, only!, { settle: true });
    return;
  }
  if (!isCurrent(scope)) return announceError(toastCopy("wordList.reopen"));
  const removed: Link[] = [];
  const kept: Link[] = [];
  for (const one of found) {
    try {
      await deleteListed(scope, one.entry, true);
      removed.push(one);
    } catch {
      kept.push(one);
    }
    if (!isCurrent(scope)) return;
  }
  if (kept.length > 0) {
    announceError(
      toastCopy("wordList.notRemovedMany", kept.length, found.length),
      {
        action: once(RETRY_LABEL, () => removeMany(scope, kept)),
      },
    );
    return;
  }
  announce(toastCopy("wordList.removedMany", removed.length), {
    reverse: {
      run: async () => {
        const failed: boolean[] = [];
        for (const one of removed)
          failed.push(
            (await addBack(scope, one, shortWords(one.entry.replace))) !== true,
          );
        const count = failed.filter(Boolean).length;
        return count === 0
          ? true
          : toastCopy("wordList.notAddedMany", count, removed.length);
      },
      done: toastCopy("wordList.readdedMany", removed.length),
      undoAriaLabel: UNDO_REMOVE_NAME,
    },
  });
}

export function removeWordFromList(
  scope: Scope,
  row: GlossaryListEntryResponse,
  options: { returnFocus?: AnnounceOptions["returnFocus"] },
): Promise<Removal> {
  return removeAndAnnounce(
    scope,
    row,
    { heard: row.match, corrected: row.replace },
    { settle: false, returnFocus: options.returnFocus },
  );
}

function addFailure(error: unknown, word: string, retry: ToastAction) {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "glossary_not_learnable" || code === "glossary_conflict")
    return { text: toastCopy("wordList.changed", word) };
  if (code === "glossary_full") return { text: toastCopy("wordList.full") };
  if (code === "project_busy")
    return { text: toastCopy("wordList.busy", word), action: retry };
  const text = toastCopy("wordList.notAdded", word, errorMessage(error));
  return code === NETWORK_ERROR_CODE ? { text, action: retry } : { text };
}

async function addNow(offered: Offered): Promise<void> {
  const { fix, entry, undo, returnFocus } = offered;
  const word = shortWords(entry.replace);
  if (!isCurrent(fix)) return announceError(toastCopy("wordList.reopen"));
  try {
    const reply = await addGlossaryEntry(
      fix.projectPath,
      fix.heard,
      fix.corrected,
    );
    if (!isCurrent(fix)) return;
    settle(fix.projectPath, [pairKey(fix), entry.id, reply.entry.id]);
    if (reply.added || reply.entry.added_at)
      notifyWordListChanged(fix.projectPath, {
        kind: "added",
        entry: reply.entry,
      });
    const shown = shortWords(reply.entry.replace);
    if (!reply.added)
      return announce(toastCopy("wordList.already", shown), { returnFocus });
    const found: Link = {
      epoch: fix.projectEpoch,
      entry: reply.entry,
      heard: fix.heard,
      corrected: fix.corrected,
    };
    link(fix.projectPath, undo, found);
    if (entryPlace(useDawStore.getState().project?.history, undo) === "undone")
      return offerRemove(fix, undo, found);
    announce(toastCopy("wordList.added", shown), {
      returnFocus,
      reverse: {
        run: async () => {
          if (!isCurrent(fix)) return false;
          try {
            await removeGlossaryEntry(fix.projectPath, reply.entry.id);
          } catch (error) {
            return removeFailure(error, shown, NO_RETRY).text;
          }
          unlink(fix.projectPath, reply.entry.id);
          settle(fix.projectPath, [pairKey(fix), reply.entry.id]);
          notifyWordListChanged(fix.projectPath, {
            kind: "removed",
            id: reply.entry.id,
          });
          return true;
        },
        done: toastCopy("wordList.removed", shown),
        undoAriaLabel: UNDO_ADD_NAME,
      },
    });
  } catch (error) {
    if (!isCurrent(fix)) return;
    const failure = addFailure(
      error,
      word,
      once(RETRY_LABEL, () => addNow(offered)),
    );
    announceError(failure.text, { returnFocus, action: failure.action });
  }
}

function offerRemove(scope: Scope, head: HistoryEntryId, found: Link): void {
  const action = once(REMOVE_LABEL, async () => {
    await removeAndAnnounce(scope, found.entry, found, { settle: true });
  });
  announce(toastCopy("wordList.stillListed", shortWords(found.entry.replace)), {
    action,
  });
  unwatch?.();
  const shown = useDawStore.getState().feedbackToast;
  if (shown?.action !== action) return;
  const id = shown.id;
  let seenHead = useDawStore.getState().project?.history?.head_id ?? null;
  const end = () => {
    stop();
    if (unwatch === end) unwatch = null;
  };
  const stop = useDawStore.subscribe((state) => {
    if (!isCurrent(scope) || state.feedbackToast?.id !== id) return end();
    const history = state.project?.history;
    const now = history?.head_id ?? null;
    if (now === seenHead) return;
    seenHead = now;
    if (entryPlace(history, head) === "present") {
      end();
      state.dismissFeedbackToast(id);
    }
  });
  unwatch = end;
}

function offerRemoveWentBack(
  scope: Scope,
  went: HistoryWentBack,
  found: readonly Link[],
): void {
  const action = once(
    found.length === 1 ? REMOVE_LABEL : REMOVE_ALL_LABEL,
    () => removeMany(scope, found),
  );
  const [only] = found;
  announce(
    found.length === 1
      ? toastCopy(
          "wordList.wentBackStillListed",
          went.label,
          shortWords(only!.entry.replace),
        )
      : toastCopy("wordList.wentBackStillListedMany", went.label, found.length),
    { undo: went.newHead, action },
  );
  unwatch?.();
  const shown = useDawStore.getState().feedbackToast;
  if (shown?.action !== action) return;
  const id = shown.id;
  let seenHead = useDawStore.getState().project?.history?.head_id ?? null;
  const end = () => {
    stop();
    if (unwatch === end) unwatch = null;
  };
  const stop = useDawStore.subscribe((state) => {
    if (!isCurrent(scope) || state.feedbackToast?.id !== id) return end();
    const now = state.project?.history?.head_id ?? null;
    if (now === seenHead) return;
    seenHead = now;
    if (now === went.newHead) return;
    end();
    state.dismissFeedbackToast(id);
  });
  unwatch = end;
}

function watchOffer(
  fix: WordFix,
  entry: GlossaryEntryResponse,
  action: ToastAction,
) {
  unwatch?.();
  const shown = useDawStore.getState().feedbackToast;
  if (shown?.action !== action) return;
  const id = shown.id;
  const end = () => {
    stop();
    if (unwatch === end) unwatch = null;
  };
  const stop = useDawStore.subscribe((state) => {
    if (!isCurrent(fix)) return end();
    const now = state.feedbackToast;
    if (now === null) {
      settle(fix.projectPath, [pairKey(fix), entry.id]);
      return end();
    }
    if (now.id !== id || now.action !== action) end();
  });
  unwatch = end;
}

export function askWordListOffer(fix: WordFix | null): PendingOffer | null {
  if (!fix || !isHostProjectKey(fix.projectPath)) return null;
  const typed: WordFix = {
    ...fix,
    heard: fix.heard.trim(),
    corrected: fix.corrected.trim(),
  };
  const { heard, corrected, projectPath } = typed;
  if (
    heard === corrected ||
    heard === "" ||
    corrected === "" ||
    heard.length > MAX_SIDE ||
    corrected.length > MAX_SIDE ||
    isSettled(projectPath, pairKey(typed))
  )
    return null;
  const mine = ++seq;
  release?.();
  const controller = new AbortController();
  let answer: GlossarySuggestionResponse | null | undefined;
  let closed = false;
  let claimed = false;
  let wake: (() => void) | null = null;
  void suggestGlossaryEntry(projectPath, heard, corrected, controller.signal)
    .then(
      (reply) => {
        answer = reply;
      },
      () => {
        answer = null;
      },
    )
    .finally(() => wake?.());

  const drop = (): null => {
    closed = true;
    controller.abort();
    return null;
  };

  const verdict = (): OfferReady | null | undefined => {
    if (closed || mine !== seq) return drop();
    if (answer === undefined) return isCurrent(typed) ? undefined : drop();
    const entry = answer?.entry;
    if (!answer?.suggest || !entry) {
      if (answer?.reason === "already")
        settle(projectPath, [pairKey(typed), ...(entry ? [entry.id] : [])]);
      return null;
    }
    if (isSettled(projectPath, entry.id)) return null;
    if (!isCurrent(typed)) return drop();
    return {
      fix: typed,
      entry,
      actionFor: (undo, returnFocus) => {
        const offered: Offered = { fix: typed, entry, undo, returnFocus };
        return once(ADD_LABEL, () => addNow(offered));
      },
    };
  };

  return {
    take: () => {
      claimed = true;
      return verdict();
    },
    ready: async (waitMs = OFFER_WAIT_MS) => {
      claimed = true;
      const first = verdict();
      if (first !== undefined) return first;
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, waitMs);
        const done = () => {
          clearTimeout(timer);
          resolve();
        };
        wake = done;
        release = done;
      });
      wake = null;
      const last = verdict();
      if (last !== undefined) return last;
      closed = true;
      controller.abort();
      return null;
    },
    cancel: () => {
      if (claimed) return;
      closed = true;
      controller.abort();
    },
  };
}

export function announceFix(
  message: string,
  options: FixOptions,
  offer: PendingOffer | null,
): void | Promise<void> {
  const { undo } = options;
  const scope = {
    projectPath: useDawStore.getState().projectPath,
    projectEpoch: useDawStore.getState().projectEpoch,
  };
  const headBefore = useDawStore.getState().project?.history?.head_id ?? null;
  const toastBefore = useDawStore.getState().feedbackToast?.id ?? null;
  const send = (ready: OfferReady | null): void => {
    if (!ready || !undo) return announce(message, options);
    const action = ready.actionFor(undo, options.returnFocus);
    announce(message, { ...options, action });
    watchOffer(ready.fix, ready.entry, action);
  };
  if (offer === null) return send(null);
  if (undo === null) {
    offer.cancel();
    return send(null);
  }
  const now = offer.take();
  if (now !== undefined) return send(now);
  return offer.ready().then((ready) => {
    if (!isCurrent(scope)) return;
    const live = useDawStore.getState();
    const head = live.project?.history?.head_id ?? null;
    const shown = live.feedbackToast;
    if (
      (head !== headBefore && head !== undo) ||
      (shown !== null && shown.id !== toastBefore)
    )
      return announce(message, { ...options, toast: false, action: undefined });
    send(ready);
  });
}

function onHistoryUndone(projectPath: string, head: HistoryEntryId): void {
  const byHead = links.get(projectPath);
  const found = byHead?.get(head);
  if (!byHead || !found) return;
  const scope = { projectPath, projectEpoch: found.epoch };
  if (!isCurrent(scope)) return;
  offerRemove(scope, head, found);
}

function onHistoryWentBack(projectPath: string, went: HistoryWentBack): void {
  const byHead = links.get(projectPath);
  if (!byHead || byHead.size === 0) return;
  const inRange = entriesBetween(
    went.history,
    went.targetEntryId,
    went.fromHead,
  );
  const found: Link[] = [];
  for (const [head, value] of byHead) {
    if (
      inRange.has(head) &&
      isCurrent({ projectPath, projectEpoch: value.epoch })
    )
      found.push(value);
  }
  const [first] = found;
  if (!first) return;
  offerRemoveWentBack({ projectPath, projectEpoch: first.epoch }, went, found);
}

export function registerWordListUndoWatch(): void {
  registerHistoryUndone(onHistoryUndone);
  registerHistoryWentBack(onHistoryWentBack);
}

export function forgetWordListOffersForTests(): void {
  settled.clear();
  settledWith.clear();
  links.clear();
  resetWordListChangedForTests();
  seq = 0;
  release = null;
  unwatch?.();
  unwatch = null;
}
