import {
  addGlossaryEntry,
  isHostProjectKey,
  NETWORK_ERROR_CODE,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "../api";
import { shortWords } from "../stage/edit/script/cutToast";
import { useDawStore } from "../state/dawStore";
import type { AnnounceOptions, ToastAction } from "../state/types";
import type {
  GlossaryEntryResponse,
  GlossaryListEntryResponse,
  GlossaryRemoveResponse,
  GlossarySuggestionResponse,
} from "../types/api.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import { ApiError, errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import {
  notifyWordListChanged,
  resetWordListChangedForTests,
} from "./wordListChanged";

export const OFFER_WAIT_MS = 300;
export const ADD_LABEL = "Add to word list";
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
  actionFor(returnFocus?: AnnounceOptions["returnFocus"]): ToastAction;
};

type PendingOffer = {
  take(): OfferReady | null | undefined;
  ready(waitMs?: number): Promise<OfferReady | null>;
  cancel(): void;
};

type Offered = {
  fix: WordFix;
  entry: GlossaryEntryResponse;
  returnFocus: AnnounceOptions["returnFocus"];
};

const settled = new Map<string, Set<string>>();
const settledWith = new Map<string, Map<string, Set<string>>>();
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

type Removal = "removed" | "failed" | "stale";

type RemoveOptions = {
  returnFocus?: AnnounceOptions["returnFocus"];
};

function removeFailure(error: unknown, word: string, retry?: ToastAction) {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "project_busy")
    return { text: toastCopy("wordList.removeBusy", word), action: retry };
  const text = toastCopy("wordList.notRemoved", word, errorMessage(error));
  return code === NETWORK_ERROR_CODE ? { text, action: retry } : { text };
}

async function removeAndAnnounce(
  scope: Scope,
  entry: Pick<GlossaryEntryResponse, "id" | "replace">,
  options: RemoveOptions,
): Promise<Removal> {
  const word = shortWords(entry.replace);
  if (!isCurrent(scope)) {
    announceError(toastCopy("wordList.reopen"));
    return "stale";
  }
  let reply: GlossaryRemoveResponse;
  try {
    reply = await removeGlossaryEntry(scope.projectPath, entry.id);
  } catch (error) {
    if (!isCurrent(scope)) return "stale";
    const failure = removeFailure(
      error,
      word,
      once(RETRY_LABEL, async () => {
        await removeAndAnnounce(scope, entry, options);
      }),
    );
    announceError(failure.text, { action: failure.action });
    return "failed";
  }
  if (!isCurrent(scope)) return "stale";
  unsettle(scope.projectPath, entry.id);
  notifyWordListChanged(scope.projectPath, { kind: "removed", id: entry.id });
  const { entry: removed } = reply;
  announce(toastCopy("wordList.removed", word), {
    returnFocus: options.returnFocus,
    undo: parseHistoryEntryId(reply.history_head_id),
    undoAriaLabel: UNDO_REMOVE_NAME,
    onUndone: removed
      ? () => {
          // Puts the row back at once, so focus can return to it.
          notifyWordListChanged(scope.projectPath, {
            kind: "added",
            entry: removed,
          });
          // A keyboard Undo already put focus back where F8 took it from.
          const active = document.activeElement;
          if (
            !active ||
            active === document.body ||
            active.closest(".ui-toast")
          )
            options.returnFocus?.()?.focus({ preventScroll: true });
        }
      : undefined,
  });
  return "removed";
}

export function removeWordFromList(
  scope: Scope,
  row: GlossaryListEntryResponse,
  options: { returnFocus?: AnnounceOptions["returnFocus"] },
): Promise<Removal> {
  return removeAndAnnounce(scope, row, options);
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
  const { fix, entry, returnFocus } = offered;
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
    announce(toastCopy("wordList.added", shown), {
      returnFocus,
      undo: parseHistoryEntryId(reply.history_head_id),
      undoAriaLabel: UNDO_ADD_NAME,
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
      actionFor: (returnFocus) => {
        const offered: Offered = { fix: typed, entry, returnFocus };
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
    const action = ready.actionFor(options.returnFocus);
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

export function forgetWordListOffersForTests(): void {
  settled.clear();
  settledWith.clear();
  resetWordListChangedForTests();
  seq = 0;
  release = null;
  unwatch?.();
  unwatch = null;
}
