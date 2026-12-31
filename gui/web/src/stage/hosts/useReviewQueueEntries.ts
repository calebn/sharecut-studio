import {
  type Dispatch,
  type SetStateAction,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { loadSessionTakes, type SessionTakes } from "../../api";
import {
  releaseSessionPreview,
  warmSessionPreview,
} from "../../audio/pendingPreview";
import { useTranscriptDetail } from "../../document/useTranscriptDetail";
import type { DebleedJob } from "../../hooks/useDebleedJob";
import {
  checkEntryOf,
  editIdOf,
  hasTakeSwitcher,
  needsReview,
  type ReviewEntry,
  reviewEntryOf,
  reviewIdOf,
  sessionEntriesOf,
  sessionIdOf,
  sessionItemId,
  takeToPlace,
  unsureEntriesOf,
  type WordTarget,
} from "../../review/reviewItems";
import { useRoomToneWaitIds } from "../../services/offlineQueue/offlineAttention";
import { selectLowConfidenceStops } from "../../transcript/lowConfidence";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type {
  CombinedUtterance,
  HistoryEntryId,
  PendingEditView,
  SessionSuggestionView,
  TrackView,
  TranscriptCheckStatus,
} from "../../types/project";
import {
  type Held,
  rangeOf,
  UNSURE_REASON,
  withDebleed,
  withFailedRun,
  withHeld,
  withRoomToneWait,
} from "./reviewHeld";
import { HOST_CHECKS_WORD, WORD_LOADING_REASON } from "./reviewQueueCopy";

type CachedProposalBase = {
  edit: PendingEditView;
  tracks: readonly TrackView[] | undefined;
  eligibleWords: ReadonlyMap<string, WordTarget> | undefined;
  base: ReviewEntry;
};

type CachedProposalResolved = {
  base: ReviewEntry;
  canDecide: boolean;
  guest: boolean;
  held: Held | undefined;
  debleedLive: DebleedJob["live"];
  run: PipelineJobSnapshot | undefined;
  wordDisabledReason: string | undefined;
  entry: ReviewEntry;
};

type CachedPickup = {
  session: SessionSuggestionView;
  tracks: readonly TrackView[] | undefined;
  takeDetail: SessionTakes | undefined;
  confirmMessage: string | undefined;
  wordDisabledReason: string | undefined;
  entry: ReviewEntry;
};

type CachedTail = {
  source: ReviewEntry;
  guest: boolean;
  wordDisabledReason: string | undefined;
  entry: ReviewEntry;
};

type EntryCache = {
  proposalBase: Map<string, CachedProposalBase>;
  proposalResolved: Map<string, CachedProposalResolved>;
  pickups: Map<string, CachedPickup>;
  tail: Map<string, CachedTail>;
};

function emptyEntryCache(): EntryCache {
  return {
    proposalBase: new Map(),
    proposalResolved: new Map(),
    pickups: new Map(),
    tail: new Map(),
  };
}

function withWordDisabledReason(
  entry: ReviewEntry,
  guest: boolean,
  wordDisabledReason: string | undefined,
): ReviewEntry {
  if (guest || !entry.content.card.unsure || !wordDisabledReason) {
    return entry;
  }
  const unsure = { ...entry.content.card.unsure };
  delete unsure.step;
  return {
    ...entry,
    content: {
      ...entry.content,
      card: {
        ...entry.content.card,
        unsure: { ...unsure, disabledReason: wordDisabledReason },
      },
    },
  };
}

export interface UseReviewQueueEntriesParams {
  guest: boolean;
  canDecide: boolean;
  projectPath: string;
  projectEpoch: number;
  pending: readonly PendingEditView[] | undefined;
  sessions: readonly SessionSuggestionView[] | undefined;
  tracks: readonly TrackView[] | undefined;
  transcriptUtterances: readonly CombinedUtterance[] | null | undefined;
  status: TranscriptCheckStatus | null;
  debleed: DebleedJob;
  itemRuns: ReadonlyMap<string, PipelineJobSnapshot>;
  commentEntries: readonly ReviewEntry[];
}

export function useReviewQueueEntries({
  guest,
  canDecide,
  projectPath,
  projectEpoch,
  pending,
  sessions,
  tracks,
  transcriptUtterances,
  status,
  debleed,
  itemRuns,
  commentEntries,
}: UseReviewQueueEntriesParams) {
  const [held, setHeld] = useState<ReadonlyMap<string, Held>>(new Map());
  const [askedPickups, setAskedPickups] = useState<ReadonlyMap<string, string>>(
    new Map(),
  );
  const [takeDetails, setTakeDetails] = useState<
    ReadonlyMap<string, SessionTakes>
  >(new Map());

  const [pendingForHeldRows, setPendingForHeldRows] = useState(pending);
  if (pendingForHeldRows !== pending) {
    setPendingForHeldRows(pending);
    const ranges = new Map(
      (pending ?? []).map((e) => [reviewIdOf(e.id), rangeOf(e)]),
    );
    const resolved = new Set(
      (pending ?? [])
        .filter((e) => !e.unsure_words?.length)
        .map((e) => reviewIdOf(e.id)),
    );
    setHeld((prev) => {
      const kept = [...prev].filter(
        ([id, h]) =>
          ranges.get(id) === h.range &&
          !(h.reason === UNSURE_REASON && resolved.has(id)),
      );
      return kept.length === prev.size ? prev : new Map(kept);
    });
  }

  const [detailsForSessions, setDetailsForSessions] = useState(sessions);
  if (detailsForSessions !== sessions) {
    setDetailsForSessions(sessions);
    const listed = new Set((sessions ?? []).map((s) => sessionItemId(s.id)));
    setAskedPickups((prev) => {
      const kept = [...prev].filter(([id]) => listed.has(id));
      return kept.length === prev.size ? prev : new Map(kept);
    });
    const sessionIds = new Set((sessions ?? []).map((s) => s.id));
    setTakeDetails((prev) => {
      const kept = [...prev].filter(([id]) => sessionIds.has(id));
      return kept.length === prev.size ? prev : new Map(kept);
    });
  }

  const utterances = guest ? null : (transcriptUtterances ?? null);
  const detail = useTranscriptDetail();
  const activeWordCount =
    detail.kind === "ready" && !guest
      ? selectLowConfidenceStops(utterances ?? []).length
      : null;
  const readyWords = useMemo(
    () =>
      detail.kind === "ready" && !guest
        ? unsureEntriesOf(pending ?? [], utterances ?? [])
        : null,
    [detail.kind, guest, pending, utterances],
  );
  const committedWords = useRef<{
    path: string;
    epoch: number;
    words: ReturnType<typeof unsureEntriesOf>;
  } | null>(null);
  const emptyWords = useMemo(() => unsureEntriesOf([], []), []);
  const words =
    readyWords ??
    (!guest &&
    committedWords.current?.path === projectPath &&
    committedWords.current.epoch === projectEpoch
      ? committedWords.current.words
      : emptyWords);
  useLayoutEffect(() => {
    if (readyWords)
      committedWords.current = {
        path: projectPath,
        epoch: projectEpoch,
        words: readyWords,
      };
    else if (
      guest ||
      committedWords.current?.path !== projectPath ||
      committedWords.current.epoch !== projectEpoch
    )
      committedWords.current = null;
  }, [readyWords, projectPath, projectEpoch, guest]);

  const wordDisabledReason =
    detail.kind === "ready"
      ? undefined
      : detail.kind === "failed"
        ? "The transcript didn't load. Try again."
        : WORD_LOADING_REASON;

  const checkEntry = useMemo(
    () => (status ? checkEntryOf(status, activeWordCount, utterances) : null),
    [status, activeWordCount, utterances],
  );
  const cacheRef = useRef<EntryCache>(emptyEntryCache());

  const { open, nextCache } = useMemo(() => {
    const prevCache = cacheRef.current;
    const nextBaseMap = new Map<string, CachedProposalBase>();
    const nextResolvedMap = new Map<string, CachedProposalResolved>();
    const nextPickupsMap = new Map<string, CachedPickup>();
    const nextTailMap = new Map<string, CachedTail>();
    const eligibleWords = guest ? undefined : words.targets;
    const openEntries: ReviewEntry[] = [];

    for (const edit of pending ?? []) {
      if (!needsReview(edit)) continue;
      const prevBase = prevCache.proposalBase.get(edit.id);
      const base =
        prevBase &&
        prevBase.edit === edit &&
        prevBase.tracks === tracks &&
        (prevBase.eligibleWords === eligibleWords ||
          !(edit.unsure_words?.length ?? 0))
          ? prevBase.base
          : reviewEntryOf(edit, tracks ?? [], eligibleWords);
      nextBaseMap.set(edit.id, { edit, tracks, eligibleWords, base });

      const id = base.item.id;
      const heldForItem = held.get(id);
      const debleedLive =
        debleed.live?.item_id && reviewIdOf(debleed.live.item_id) === id
          ? debleed.live
          : null;
      const run = heldForItem !== undefined ? undefined : itemRuns.get(edit.id);
      const disabledForItem =
        !guest && base.content.card.unsure && wordDisabledReason
          ? wordDisabledReason
          : undefined;
      const prevResolved = prevCache.proposalResolved.get(id);
      let entry: ReviewEntry;
      if (
        prevResolved &&
        prevResolved.base === base &&
        prevResolved.canDecide === canDecide &&
        prevResolved.guest === guest &&
        prevResolved.held === heldForItem &&
        prevResolved.debleedLive === debleedLive &&
        prevResolved.run === run &&
        prevResolved.wordDisabledReason === disabledForItem
      ) {
        entry = prevResolved.entry;
      } else {
        const item = canDecide
          ? base.item
          : { ...base.item, mine: true as const };
        const raw =
          guest && item.unsure
            ? {
                item: { ...item, blocked: true, hostOnly: true },
                content: {
                  ...base.content,
                  card: { ...base.content.card, why: HOST_CHECKS_WORD },
                },
              }
            : withFailedRun(
                withDebleed(
                  withHeld({ item, content: base.content }, heldForItem),
                  debleed,
                ),
                run,
              );
        entry = withWordDisabledReason(raw, guest, wordDisabledReason);
      }
      nextResolvedMap.set(id, {
        base,
        canDecide,
        guest,
        held: heldForItem,
        debleedLive,
        run,
        wordDisabledReason: disabledForItem,
        entry,
      });
      openEntries.push(entry);
    }

    for (const session of sessions ?? []) {
      const id = sessionItemId(session.id);
      const takeDetail = takeDetails.get(session.id);
      const confirmMessage = askedPickups.get(id);
      const prevPickup = prevCache.pickups.get(session.id);
      let entry: ReviewEntry;
      if (
        prevPickup &&
        prevPickup.session === session &&
        prevPickup.tracks === tracks &&
        prevPickup.takeDetail === takeDetail &&
        prevPickup.confirmMessage === confirmMessage &&
        prevPickup.wordDisabledReason === wordDisabledReason
      ) {
        entry = prevPickup.entry;
      } else {
        const built = sessionEntriesOf(
          [session],
          tracks ?? [],
          takeDetails,
        )[0]!;
        const withConfirm = confirmMessage
          ? {
              item: built.item,
              content: {
                ...built.content,
                confirm: { message: confirmMessage },
              },
            }
          : built;
        entry = withWordDisabledReason(withConfirm, guest, wordDisabledReason);
      }
      nextPickupsMap.set(session.id, {
        session,
        tracks,
        takeDetail,
        confirmMessage,
        wordDisabledReason,
        entry,
      });
      openEntries.push(entry);
    }

    const tailSources: ReviewEntry[] = [
      ...words.entries,
      ...(checkEntry ? [checkEntry] : []),
      ...commentEntries,
    ];
    for (const source of tailSources) {
      const id = source.item.id;
      const prevTail = prevCache.tail.get(id);
      const entry =
        prevTail &&
        prevTail.source === source &&
        prevTail.guest === guest &&
        prevTail.wordDisabledReason === wordDisabledReason
          ? prevTail.entry
          : withWordDisabledReason(source, guest, wordDisabledReason);
      nextTailMap.set(id, {
        source,
        guest,
        wordDisabledReason,
        entry,
      });
      openEntries.push(entry);
    }

    return {
      open: openEntries,
      nextCache: {
        proposalBase: nextBaseMap,
        proposalResolved: nextResolvedMap,
        pickups: nextPickupsMap,
        tail: nextTailMap,
      },
    };
  }, [
    guest,
    wordDisabledReason,
    canDecide,
    pending,
    held,
    debleed,
    itemRuns,
    checkEntry,
    words,
    commentEntries,
    sessions,
    tracks,
    askedPickups,
    takeDetails,
  ]);
  useLayoutEffect(() => {
    cacheRef.current = nextCache;
  }, [nextCache]);

  const waiting = useRoomToneWaitIds(projectPath);
  const marked = useMemo(
    () =>
      waiting.size === 0
        ? open
        : open.map((entry) =>
            withRoomToneWait(entry, waiting.has(editIdOf(entry.item.id) ?? "")),
          ),
    [open, waiting],
  );

  return {
    open: marked,
    setHeld,
    setAskedPickups,
    setTakeDetails,
    words,
    detail,
    wordDisabledReason,
  };
}

export interface UseSessionPreviewSyncParams {
  selectedId: string | null;
  sessions: readonly SessionSuggestionView[] | undefined;
  head: HistoryEntryId | null;
  guest: boolean;
  projectPath: string;
  setTakeDetails: Dispatch<SetStateAction<ReadonlyMap<string, SessionTakes>>>;
}

export function useSessionPreviewSync({
  selectedId,
  sessions,
  head,
  guest,
  projectPath,
  setTakeDetails,
}: UseSessionPreviewSyncParams) {
  const selectedSession = sessionIdOf(selectedId ?? "");
  const selectedRow = sessions?.find((s) => s.id === selectedSession);
  const selectedTake = selectedRow ? takeToPlace(selectedRow) : undefined;
  useEffect(() => {
    if (selectedSession && !guest)
      void warmSessionPreview(projectPath, selectedSession, selectedTake);
  }, [selectedSession, selectedTake, guest, projectPath]);
  useEffect(
    () => () => {
      if (selectedSession) releaseSessionPreview(selectedSession);
    },
    [selectedSession],
  );
  const detailKey = selectedRow
    ? `${selectedRow.id}|${selectedRow.selected_take}|${selectedRow.take_indexes.join(",")}|${head}`
    : null;
  const wantsDetail = !!selectedRow && hasTakeSwitcher(selectedRow);
  useEffect(() => {
    if (!detailKey || !wantsDetail || !selectedSession || guest) return;
    const controller = new AbortController();
    loadSessionTakes(projectPath, selectedSession, controller.signal)
      .then((reply) => {
        if (controller.signal.aborted) return;
        setTakeDetails((prev) => new Map(prev).set(reply.suggestion_id, reply));
      })
      // The switcher still works without the detail; Accept names any refusal.
      .catch(() => undefined);
    return () => controller.abort();
  }, [
    detailKey,
    wantsDetail,
    selectedSession,
    guest,
    projectPath,
    setTakeDetails,
  ]);
  // Whatever changes the chosen take (our pick, Undo, another client), what was playing is the old one.
  const chosenTakes = useRef(new Map<string, number | undefined>());
  useEffect(() => {
    const next = new Map((sessions ?? []).map((s) => [s.id, takeToPlace(s)]));
    for (const [id, take] of next)
      if (chosenTakes.current.has(id) && chosenTakes.current.get(id) !== take)
        releaseSessionPreview(id);
    chosenTakes.current = next;
  }, [sessions]);
}
