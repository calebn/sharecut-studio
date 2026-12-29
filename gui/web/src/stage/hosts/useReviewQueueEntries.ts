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
  type ReviewEntry,
  reviewEntriesOf,
  reviewIdOf,
  sessionEntriesOf,
  sessionIdOf,
  sessionItemId,
  takeToPlace,
  unsureEntriesOf,
} from "../../review/reviewItems";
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
} from "./reviewHeld";
import { HOST_CHECKS_WORD, WORD_LOADING_REASON } from "./reviewQueueCopy";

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

  const open = useMemo<ReviewEntry[]>(() => {
    const eligibleWords = guest ? undefined : words.targets;
    const proposals = reviewEntriesOf(
      pending ?? [],
      tracks ?? [],
      eligibleWords,
    );
    const entries = proposals.map(({ item: found, content }) => {
      const item = canDecide ? found : { ...found, mine: true as const };
      if (guest && item.unsure)
        return {
          item: { ...item, blocked: true, hostOnly: true },
          content: {
            ...content,
            card: { ...content.card, why: HOST_CHECKS_WORD },
          },
        };
      return withFailedRun(
        withDebleed(withHeld({ item, content }, held.get(item.id)), debleed),
        held.has(item.id) ? undefined : itemRuns.get(editIdOf(found.id) ?? ""),
      );
    });
    const check = status && checkEntryOf(status, activeWordCount, utterances);
    const pickups = sessionEntriesOf(
      sessions ?? [],
      tracks ?? [],
      takeDetails,
    ).map(({ item, content }) => {
      const message = askedPickups.get(item.id);
      return message
        ? { item, content: { ...content, confirm: { message } } }
        : { item, content };
    });
    return [
      ...entries,
      ...pickups,
      ...words.entries,
      ...(check ? [check] : []),
      ...commentEntries,
    ].map((entry) => {
      if (guest || !entry.content.card.unsure || !wordDisabledReason)
        return entry;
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
    });
  }, [
    guest,
    wordDisabledReason,
    canDecide,
    pending,
    held,
    debleed,
    itemRuns,
    status,
    utterances,
    activeWordCount,
    words,
    commentEntries,
    sessions,
    tracks,
    askedPickups,
    takeDetails,
  ]);

  return {
    open,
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
