import { useEffect, useMemo, useRef, useState } from "react";
import { selectSessionTakeCommand } from "../../api";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { currentDocumentSeq } from "../../document/cursor";
import { useDebleedJob } from "../../hooks/useDebleedJob";
import { REFINE_GATE_GUI_MESSAGE } from "../../inspector/TranscriptRefineRecovery";
import { confirmWord } from "../../review/confirmedWords";
import type { BulkProgress } from "../../review/ReviewQueue";
import {
  CHECK_ID,
  checkEntryOf,
  commentItemId,
  editIdOf,
  hasTakeSwitcher,
  reviewIdOf,
  sessionIdOf,
  takeToPlace,
  type WordTarget,
  wordIdOf,
} from "../../review/reviewItems";
import type { ReviewIntent } from "../../review/reviewQueueModel";
import { landPlan } from "../../review/reviewQueueModel";
import { useReviewSession } from "../../review/reviewSession";
import {
  refreshTranscriptCheck,
  useHostTranscriptCheck,
} from "../../review/transcriptCheckCache";
import {
  canReviewPendingEdit,
  isGuestSession,
  isShareProjectKey,
} from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import type { AuditionSide } from "../../system/auditionWindow";
import {
  announceFix,
  askWordListOffer,
  wordFix,
} from "../../transcript/wordListOffer";
import type { HistoryEntryId } from "../../types/project";
import {
  ApiError,
  errorMessage,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "../../utils/apiError";
import {
  PENDING_REVIEW_QUEUED_MESSAGE,
  ROOM_TONE_WAIT_MESSAGE,
} from "../../utils/pendingEditLabels";
import { bulkReviewHeldMessage } from "../../utils/pendingReviewPass";
import { useStableCallback } from "../../utils/useStableCallback";
import { chooseAuditionSide } from "../frame/auditionSide";
import { auditionSideOf } from "../frame/playerModel";
import { addUnappliedHeld, heldAfter } from "./reviewHeld";
import {
  changedMessage,
  decideSessionPickup,
  hearReviewItem,
  openReviewItemInEdit,
  type Reply,
  sendReviewDecision,
  settleTranscriptCheck,
  undoSteps,
  type Wrote,
} from "./reviewQueueActions";
import {
  CLOSER_LOOK,
  CUT_AGAIN,
  heldMessage,
  LEFT_AS_IS,
  RELOAD_FAILED,
} from "./reviewQueueCopy";
import { useReviewAttention } from "./useReviewAttention";
import { useReviewComments } from "./useReviewComments";
import {
  useReviewQueueEntries,
  useSessionPreviewSync,
} from "./useReviewQueueEntries";

export function useReviewQueue(guestShare = false) {
  const {
    project,
    projectPath,
    projectEpoch,
    shell,
    guestMode,
    shareCapabilities,
    shareAuthor,
    picked,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    projectEpoch: s.projectEpoch,
    shell: s.shellBreakpoint,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
    shareAuthor: s.shareAuthor,
    picked: s.selection?.kind === "comment" ? s.selection : null,
  }));
  const guest = isGuestSession(projectPath, guestMode, guestShare);
  const comments = useReviewComments(guest);
  const side = useDawStore((s) => auditionSideOf(s.auditionMode));
  const debleed = useDebleedJob();
  const itemRuns = useDawStore((s) => s.itemRuns);
  const attention = useReviewAttention(projectPath);
  const head = project?.history.head_id ?? null;
  const status = useHostTranscriptCheck(
    !guest,
    projectPath,
    projectEpoch,
    head,
  );
  const [bulkRunning, setBulkRunning] = useState<BulkProgress | null>(null);
  const settled = useRef(
    new Map<string, { head: HistoryEntryId; seq: number }>(),
  );
  const stageRef = useRef<HTMLDivElement>(null);
  const confirmed = useRef(new Set<string>());
  const switching = useRef(new Set<string>());
  const canDecide =
    !guest || canReviewPendingEdit(projectPath, shareCapabilities);
  // A guest who cannot decide sees only the suggestions their own link made.
  const pending = useMemo(
    () =>
      canDecide
        ? project?.pending_edits
        : guest && shareAuthor != null
          ? project?.pending_edits?.filter((e) => e.author === shareAuthor)
          : undefined,
    [canDecide, guest, shareAuthor, project?.pending_edits],
  );
  const sessions = guest ? undefined : project?.session_suggestions;
  const tracks = project?.tracks;

  const refreshStatus = useStableCallback(async () => {
    if (guest || isShareProjectKey(projectPath)) return null;
    return refreshTranscriptCheck(projectPath, projectEpoch, { force: true });
  });

  const {
    open,
    setHeld,
    setAskedPickups,
    setTakeDetails,
    words,
    detail,
    wordDisabledReason,
  } = useReviewQueueEntries({
    guest,
    canDecide,
    projectPath,
    projectEpoch,
    pending,
    sessions,
    tracks,
    transcriptUtterances: project?.transcript?.utterances,
    status,
    debleed,
    itemRuns,
    commentEntries: comments.entries,
  });

  const documentKey = JSON.stringify([projectPath, projectEpoch]);
  const pickup = useDawStore((s) => s.pendingReviewItem);
  const session = useReviewSession(open, { selectedId: pickup ?? undefined });
  const prevOpeningRef = useRef({
    key: documentKey,
    selectedId: session.props.selectedId,
  });
  useEffect(() => {
    const prev = prevOpeningRef.current;
    const nextSelectedId = session.props.selectedId;
    prevOpeningRef.current = { key: documentKey, selectedId: nextSelectedId };
    if (
      prev.key === documentKey &&
      shell === "phone" &&
      session.props.onEngage !== undefined &&
      prev.selectedId !== null &&
      prev.selectedId !== CHECK_ID &&
      nextSelectedId === CHECK_ID
    ) {
      useDawStore
        .getState()
        .announceStatus("Opened on: Check the transcript before cutting", {
          toast: false,
        });
    }
  }, [documentKey, shell, session.props.selectedId, session.props.onEngage]);
  useEffect(() => {
    if (pickup) {
      useDawStore.getState().setPendingReviewItem(null);
    }
  }, [pickup]);
  const { revert } = session;
  const select = useStableCallback(session.props.onSelect);
  const selected = useStableCallback(() => session.props.selectedId);
  const onFilter = useStableCallback(session.props.onFilter);
  const land = useStableCallback((id: string) => {
    const plan = landPlan(
      open.map((e) => e.item),
      id,
      session.props.filter,
    );
    if (plan.resetFilter) onFilter("all");
    if (plan.select) select(id);
  });
  useEffect(() => {
    if (picked) land(commentItemId(picked.id));
  }, [picked, land]);

  useSessionPreviewSync({
    selectedId: session.props.selectedId,
    sessions,
    head,
    guest,
    projectPath,
    setTakeDetails,
  });

  useEffect(() => {
    const listed = new Set(open.map((e) => e.item.id));
    const back = [...settled.current].filter(
      ([id, at]) =>
        listed.has(id) && at.head !== head && currentDocumentSeq() > at.seq,
    );
    for (const [id] of back) settled.current.delete(id);
    if (back.length) revert(back.map(([id]) => id));
  }, [open, head, revert]);

  /** Marks the cuts a Fix frees and returns their ids, so Undo can hold exactly those. */
  const releaseCuts = (wordId: string, text: string) => {
    confirmWord(confirmed.current, wordId, text);
    const freed: string[] = [];
    for (const edit of useDawStore.getState().project?.pending_edits ?? []) {
      const unsure = edit.unsure_words ?? [];
      if (
        !edit.applied &&
        unsure.length &&
        unsure.every((w) =>
          confirmed.current.has(
            wordIdOf(w.track_id, w.source_id, w.word_index),
          ),
        )
      ) {
        const id = reviewIdOf(edit.id);
        session.props.onLooksRight(id);
        freed.push(id);
      }
    }
    return freed;
  };

  const currentWord = (id: string): WordTarget | undefined => {
    const live = useDawStore.getState();
    return live.projectPath === projectPath &&
      live.projectEpoch === projectEpoch &&
      live.project === project &&
      detail.kind === "ready" &&
      live.project?.meta.hydration?.transcript_words !== false
      ? words.targets.get(id)
      : undefined;
  };

  const onHold = useStableCallback((count: number) => {
    useDawStore.getState().announceStatus(heldMessage(count));
  });

  const onDecide = useStableCallback(async (intent: ReviewIntent) => {
    const live = useDawStore.getState();
    if (live.projectPath !== projectPath || live.projectEpoch !== projectEpoch)
      return false;
    if (intent.ids.some((id) => id.startsWith("word:") && !currentWord(id)))
      return false;
    const plan = session.decide(intent);
    if (!plan) return;
    const primaryId = intent.ids[0] ?? "";
    const suggestionId = sessionIdOf(primaryId);
    if (suggestionId)
      return decideSessionPickup({
        intent,
        plan,
        suggestionId,
        guest,
        refreshStatus,
        revert: session.revert,
        setAskedPickups,
        settled,
        stageRef,
      });
    const back = (ids: readonly string[]) =>
      session.revert(ids, plan.selectedId);
    const { projectPath: path, projectEpoch: epoch } = useDawStore.getState();
    const { announceStatus: say } = useDawStore.getState();
    const ledger = () => useDawStore.getState().project?.pending_edits ?? [];
    const current = () => {
      const s = useDawStore.getState();
      return s.projectPath === path && s.projectEpoch === epoch;
    };
    const ids = plan.decidedIds.flatMap((id) => editIdOf(id) ?? []);
    const target = words.targets.get(primaryId);
    const text = intent.text?.trim() || target?.text || "";
    const changed = !!target && text !== target.text;
    const word = target && { target, text };
    const closes = plan.decidedIds.includes(CHECK_ID);
    const seen = status;
    const complete =
      useDawStore.getState().project?.meta?.hydration?.transcript_words !==
      false;
    const group = intent.group
      ? session.props.items.find((i) => i.id === intent.ids[0])
      : undefined;
    if (group) {
      setBulkRunning({
        kind: group.kind,
        total: ids.length,
        startedAtSec: Date.now() / 1000,
      });
      say(`Applying ${ids.length} changes…`);
    }
    const wrote: Wrote = {};
    const said =
      target && changed ? `Fixed “${target.text}” to “${text}”` : plan.message;
    const fix = target && changed && wordFix(path, epoch, target.text, text);
    const offer = askWordListOffer(guest || !fix ? null : fix);
    try {
      let reply: Reply | void | null = await sendReviewDecision({
        path,
        epoch,
        intent,
        ids,
        items: session.props.items,
        word,
        check: closes,
        fingerprint: seen?.fingerprint,
        wrote,
      });
      if (!current()) return;
      if (reply?.queued && reply.landing) {
        if (reply.whenMeasuring) {
          if (group) setBulkRunning(null);
          say(PENDING_REVIEW_QUEUED_MESSAGE);
          if (!(await reply.whenMeasuring) || !current()) return;
        }
        back(plan.decidedIds);
        if (group) setBulkRunning(null);
        say(ROOM_TONE_WAIT_MESSAGE);
        reply = await reply.landing;
        if (!reply || !current()) return;
        plan.redo();
      }
      const freed = target ? releaseCuts(primaryId, text) : [];
      const marked = word
        ? await settleTranscriptCheck({
            path,
            epoch,
            seen,
            closes,
            changed,
            complete,
            wrote,
            guest,
            revert,
          })
        : undefined;
      const message = typeof marked === "string" ? `${said}. ${marked}` : said;
      if (intent.waive || closes || changed) void refreshStatus();
      if (!current()) return;
      if (marked === false) return false;
      if (!reply)
        return say(
          plan.message,
          wrote.signed
            ? {
                undo: wrote.signed,
                onUndone: () => {
                  if (current()) revert([CHECK_ID]);
                  void refreshStatus();
                },
                returnFocus: () => stageRef.current,
              }
            : undefined,
        );
      if (reply.queued) return say(PENDING_REVIEW_QUEUED_MESSAGE);
      const heldCuts = [...(reply.held ?? [])];
      const left = ids.length - heldCuts.length;
      if (
        ids.length > 0 &&
        intent.result === "applied" &&
        (reply.count === null || reply.count < left)
      ) {
        await refreshDocumentProject(path).catch(() => null);
        if (!current()) return;
        addUnappliedHeld(heldCuts, ledger(), ids, CLOSER_LOOK);
      }
      if (intent.result === "applied" && !word)
        setHeld((prev) => heldAfter(prev, ids, heldCuts, ledger()));
      if (heldCuts.length) back(heldCuts.map((h) => reviewIdOf(h.id)));
      if (reply.historyHead)
        for (const id of ids)
          if (!heldCuts.some((h) => h.id === id))
            settled.current.set(reviewIdOf(id), {
              head: reply.historyHead,
              seq: currentDocumentSeq(),
            });
      void announceFix(
        heldCuts.length
          ? bulkReviewHeldMessage(
              reply.count ?? ids.length - heldCuts.length,
              heldCuts,
            )
          : reply.loweredToLeave
            ? LEFT_AS_IS
            : message,
        {
          ...(reply.count === 0 && heldCuts.length
            ? { undo: null }
            : undoSteps(wrote, reply.historyHead)),
          droppedChapterTitles: reply.droppedChapterTitles,
          onUndone: () => {
            confirmed.current.delete(primaryId);
            session.revert(plan.decidedIds, undefined, freed);
            // A same-text Undo reply keeps the old timed words, so reload them.
            if (target && current())
              void refreshDocumentProject(path, "full").catch(() => {
                if (current()) say(RELOAD_FAILED, { tone: "error" });
              });
            if (intent.waive || closes || changed) void refreshStatus();
            stageRef.current?.focus({ preventScroll: true });
          },
          returnFocus: () => stageRef.current,
        },
        heldCuts.length || reply.loweredToLeave ? null : offer,
      );
      return true;
    } catch (error) {
      back(plan.decidedIds);
      if (!current()) return false;
      const gate =
        error instanceof ApiError &&
        error.code === TRANSCRIPT_REFINE_REQUIRED_CODE;
      const changedText = changedMessage(error);
      const next =
        gate || intent.waive || changedText ? await refreshStatus() : null;
      if (!current()) return false;
      if (next && checkEntryOf(next, null) && !changedText && !intent.waive)
        say(CUT_AGAIN);
      else
        say(
          changedText ??
            (gate
              ? REFINE_GATE_GUI_MESSAGE
              : errorMessage(error, undefined, { guest })),
          {
            tone: "error",
          },
        );
      return false;
    } finally {
      offer?.cancel();
      // One slot: ReviewStage.bulk() refuses to start while bulkRunning is set.
      if (group) setBulkRunning(null);
    }
  });

  const onHear = useStableCallback(async (id: string, side: AuditionSide) =>
    hearReviewItem({
      id,
      side,
      projectPath,
      guest,
      sessions,
      wordDisabledReason,
      currentWord,
    }),
  );

  /** Pick the take Accept places; choosing the one already chosen sends nothing. */
  const onSelectTake = useStableCallback(
    async (id: string, takeIndex: number) => {
      const suggestionId = sessionIdOf(id);
      const row = sessions?.find((s) => s.id === suggestionId);
      if (!suggestionId || !row || guest || !hasTakeSwitcher(row)) return;
      if (takeToPlace(row) === takeIndex) return;
      if (switching.current.has(suggestionId)) return;
      switching.current.add(suggestionId);
      const { projectPath: path, projectEpoch: epoch } = useDawStore.getState();
      try {
        await selectSessionTakeCommand(path, suggestionId, takeIndex);
      } catch (error) {
        const s = useDawStore.getState();
        if (s.projectPath === path && s.projectEpoch === epoch)
          s.announceStatus(
            errorMessage(error, undefined, {
              guest: isGuestSession(s.projectPath, s.guestMode, guestShare),
            }),
            { tone: "error" },
          );
        return false;
      } finally {
        switching.current.delete(suggestionId);
      }
    },
  );

  const onOpenInEdit = useStableCallback(async (id: string) =>
    openReviewItemInEdit({
      id,
      sessions,
      pending,
      wordDisabledReason,
      currentWord,
    }),
  );

  return {
    onAttachPictureFrame: comments.onAttachPictureFrame,
    stageProps: {
      ...session.props,
      ref: stageRef,
      duration: project?.timeline_duration_sec ?? 0,
      layout: shell === "phone" ? ("phone" as const) : ("desktop" as const),
      bulkRunning: bulkRunning ?? undefined,
      wordDetail: guest ? undefined : detail,
      documentKey,
      guest,
      canDecide,
      attention,
      ...(guest ? {} : { side, onSide: chooseAuditionSide }),
      ...comments.stageProps,
      onDecide,
      onHold,
      checkPending: Boolean(status && checkEntryOf(status, null)),
      onHear,
      onSelectTake,
      onOpenInEdit,
      onComment: comments.onComment,
      onResolve: (id: string) =>
        comments.onResolve(id, {
          ...session.props,
          selected,
          root: () => stageRef.current,
        }),
    },
  };
}
