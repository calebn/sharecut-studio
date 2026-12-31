import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  approveEdits,
  createComment,
  rejectEdits,
  updatePendingEdit,
} from "../../api";
import {
  type PendingEditBaseline,
  pendingEditBaseline,
} from "../../api/documentEdits";
import { acceptPending } from "../../commands/pendingAccept";
import {
  actionBarOwnsPendingVerbs,
  EXACT_RANGE_REVIEW_REASON,
  pendingAcceptRoute,
  pendingBarWords,
  pendingDecisionBusy,
  registerPendingDecider,
} from "../../commands/pendingDecision";
import { seekTransport } from "../../commands/seek";
import { useCommentActions } from "../../comments";
import { keptLine } from "../../comments/keptLine";
import { timesHead } from "../../document/timesHead";
import { useItemMutation } from "../../hooks/useProjectMutation";
import { TrackToggleRow } from "../../inspector/TrackToggleRow";
import {
  REFINE_GATE_GUI_MESSAGE,
  TranscriptRefineRecovery,
} from "../../inspector/TranscriptRefineRecovery";
import { useQueuedReviewNotice } from "../../inspector/useQueuedReviewNotice";
import { useCommentPicture } from "../../panels/useCommentPicture";
import { presenceAnchor, presenceAnchorProps } from "../../presence/anchors";
import { decisionKindOf } from "../../review/reviewItems";
import { useRoomToneWaitIds } from "../../services/offlineQueue/offlineAttention";
import {
  canComment,
  canReply,
  canRetimePendingEdit,
  canReviewPendingEdit,
  commentRole,
  isShareProjectKey,
  shareTokenFromKey,
} from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { postWaitsFor } from "../../state/editHold";
import { useItemDrafts } from "../../state/unsentText";
import { useDaw } from "../../state/useDaw";
import { CommentCard } from "../../system/CommentCard";
import { Composer } from "../../system/Composer";
import { DecisionCard } from "../../system/DecisionCard";
import { ScrubField } from "../../system/ScrubField";
import { formatSeconds } from "../../system/seconds";
import { snapActive } from "../../timeline/snapOverlay";
import type { PendingEditView } from "../../types/project";
import { InlineError } from "../../ui";
import { BUSY_REASON, useDisabledReasonNote } from "../../ui/disabledReason";
import {
  errorMessage,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "../../utils/apiError";
import { personOf } from "../../utils/clipLabels";
import {
  resolveCommentActor,
  sessionDisplayName,
} from "../../utils/commentAuthor";
import { isNonSplitTimelineOp, isPendingProposalOp } from "../../utils/edits";
import { isKept, newPostKey } from "../../utils/keptPost";
import {
  pendingReasonLabel,
  pendingTypeLabel,
  ROOM_TONE_WAIT_LABEL,
  ROOM_TONE_WAIT_MESSAGE,
} from "../../utils/pendingEditLabels";
import { pendingEditTimingFieldId } from "../../utils/pendingEditTimingField";
import {
  capturePendingReview,
  finishPendingReview,
} from "../../utils/pendingReviewPass";
import type { PreviewMode } from "../../utils/playRange";
import { formatTimeMs } from "../../utils/time";
import { commentCardOf } from "../hosts/commentCardData";
import { PendingPreview } from "./PendingPreview";
import { PendingProposalSummary } from "./pendingProposalSummary";
import { usePendingEditWarm } from "./usePendingEditWarm";

type TimingCapture = Readonly<{
  projectPath: string;
  projectEpoch: number;
  editId: string;
  identity: string;
  expected: PendingEditBaseline;
}>;

function sourceTime(value: number | null): string {
  return value === null ? "Unavailable" : formatTimeMs(value);
}

/** Where the edit is on the timeline, with the step of History that this was read at. */
function placeNow(edit: PendingEditView, isSplit: boolean) {
  const start = edit.timeline_start ?? edit.source_start;
  return {
    start,
    end: isSplit ? start : (edit.timeline_end ?? edit.source_end),
    spans: edit.exact_range?.intervals,
    headId: timesHead(),
  };
}

/** Warms and releases this edit's previews without re-rendering the body on mix changes. */
function PendingWarm({
  projectPath,
  editId,
}: {
  projectPath: string;
  editId: string;
}) {
  usePendingEditWarm(projectPath, editId, true);
  return null;
}

/** Asking again with the same words after a failure keeps the key, so a try that landed is not made twice. */
const askAttempts = new Map<string, string>();
/**
 * Where an edit was, and at which step, when the question on it was begun: a time typed in it means
 * that show, also when someone edits before it is sent. Kept as long as the draft is.
 */
const askPlaces = new Map<string, ReturnType<typeof placeNow>>();

export function PendingEditBody({
  edit,
  verbsOnBar = false,
}: {
  edit: PendingEditView;
  verbsOnBar?: boolean;
}) {
  const pictureAt = useCommentPicture();
  const {
    project,
    projectPath,
    projectEpoch,
    guestMode,
    shareCapabilities,
    shareAuthor,
    frozenReview,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    projectEpoch: s.projectEpoch,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
    shareAuthor: s.shareAuthor,
    frozenReview: s.frozenReview,
  }));
  const isSplit = edit.type === "split";
  const isProposal = isPendingProposalOp(edit.type);
  const timelineOnly = isNonSplitTimelineOp(edit);
  const canApply = canReviewPendingEdit(projectPath, shareCapabilities);
  const canNudge =
    !edit.exact_range &&
    !timelineOnly &&
    edit.source_start != null &&
    edit.source_end != null &&
    canRetimePendingEdit(
      projectPath,
      shareCapabilities,
      shareAuthor,
      edit.author,
      frozenReview,
    );
  const mayAsk = canComment(projectPath, guestMode, shareCapabilities);
  const mayReply = canReply(projectPath, guestMode, shareCapabilities);
  const { busy, error, errorCode, setError, run } = useItemMutation(edit.id);
  // The bar's Cut hit the transcript-refine gate: the recovery form shows here as if the sheet's
  // own approve had.
  const barRefineGate = useDawStore((s) => s.pendingRefineGate === edit.id);
  const deciding = useDawStore((s) => pendingDecisionBusy(s, edit.id));
  const refineCode = barRefineGate
    ? TRANSCRIPT_REFINE_REQUIRED_CODE
    : errorCode;
  const refineError = barRefineGate
    ? (error ?? REFINE_GATE_GUI_MESSAGE)
    : error;
  const {
    noticeText: queuedNoticeText,
    queued,
    checking: checkingQueue,
    settlement,
    setQueued,
  } = useQueuedReviewNotice(projectPath, edit.id);
  const waitingRoomTone = useRoomToneWaitIds(projectPath).has(edit.id);
  const noticeText = waitingRoomTone
    ? ROOM_TONE_WAIT_MESSAGE
    : queuedNoticeText;
  const timingBusy = busy || queued || checkingQueue || waitingRoomTone;
  const timingWait = useDisabledReasonNote(
    noticeText ?? (canNudge && busy ? BUSY_REASON : undefined),
    "ui-field-hint",
    true,
  );
  const timingNoteId = canNudge
    ? timingWait.describedBy["aria-describedby"]
    : undefined;
  const [previewMode, setPreviewMode] = useState<PreviewMode>(
    edit.suggest_reason ? "current" : "suggested",
  );
  const altHeld = useRef(false);
  useEffect(() => {
    const follow = (event: KeyboardEvent | PointerEvent) => {
      altHeld.current = event.altKey;
    };
    const release = () => {
      altHeld.current = false;
    };
    const events = ["keydown", "keyup", "pointerdown", "pointerup"] as const;
    for (const name of events) window.addEventListener(name, follow, true);
    window.addEventListener("blur", release);
    return () => {
      for (const name of events) window.removeEventListener(name, follow, true);
      window.removeEventListener("blur", release);
    };
  }, []);
  const [enteredEdge, setEnteredEdge] = useState<Readonly<{
    edge: "start" | "end";
    value: number;
    commandId: string;
  }> | null>(null);
  const timingIdentity = JSON.stringify([
    projectPath,
    projectEpoch,
    edit.id,
    edit.track_id,
    edit.type,
    edit.timebase ?? "source",
  ]);
  const previousTiming = useRef({ identity: timingIdentity });
  const role = commentRole(projectPath, guestMode);
  const [author, setAuthor] = useState(() => sessionDisplayName(role));
  const drafts = useItemDrafts("Your note");
  const askBody = drafts.textOf(edit.id);
  const askKey = JSON.stringify([projectPath, edit.id]);
  const replyField = useRef<HTMLTextAreaElement | null>(null);
  const focusReplyOnMount = useRef(false);
  const setReplyField = useCallback((node: HTMLTextAreaElement | null) => {
    replyField.current = node;
    if (node && focusReplyOnMount.current) {
      focusReplyOnMount.current = false;
      node.focus();
    }
  }, []);
  const shownId = useRef<string | null>(edit.id);
  useEffect(() => {
    shownId.current = edit.id;
    focusReplyOnMount.current = false;
    return () => {
      shownId.current = null;
    };
  }, [edit.id]);
  const {
    busy: threadBusy,
    error: threadError,
    setError: setThreadError,
    resolve,
    typing,
    reply,
    toggleAction,
  } = useCommentActions({ role, author, setAuthor });

  const thread = useMemo(
    () =>
      (project?.comments ?? []).find((c) => c.edit_decision_id === edit.id) ??
      null,
    [project?.comments, edit.id],
  );

  useEffect(() => {
    setError(null);
    setQueued(false);
  }, [timingIdentity, setError, setQueued]);

  useEffect(() => {
    previousTiming.current = { identity: timingIdentity };
    setPreviewMode(edit.suggest_reason ? "current" : "suggested");
  }, [timingIdentity, edit.id, edit.suggest_reason]);

  const runAction = async (
    action: "approve" | "reject",
    fromBar = false,
  ): Promise<string | null> => {
    if (waitingRoomTone) return ROOM_TONE_WAIT_LABEL;
    if (timingBusy) return BUSY_REASON;
    const live = useDawStore.getState();
    // The bar's Cut and Keep run through here with the flag already set; the sheet's own
    // buttons take it, so the two never decide one edit at once.
    if (!fromBar && pendingDecisionBusy(live, edit.id)) return BUSY_REASON;
    const currentEdit = live.project?.pending_edits.find(
      (item) => item.id === edit.id,
    );
    if (
      live.projectPath !== projectPath ||
      live.projectEpoch !== projectEpoch ||
      !currentEdit
    )
      return "That suggestion is gone";
    if (!canReviewPendingEdit(live.projectPath, live.shareCapabilities))
      return "This link cannot decide suggestions";
    const selection = live.selection;
    const capture = capturePendingReview(action, projectPath, currentEdit);
    setQueued(false);
    live.setPendingRefineGate(null);
    if (!fromBar) live.setPendingDecisionInFlight(edit.id);
    try {
      await run(async () => {
        let outcome: Awaited<ReturnType<typeof approveEdits>>;
        try {
          if (
            action === "approve" &&
            pendingAcceptRoute(currentEdit) === "own"
          ) {
            const accepted = await acceptPending(projectPath, currentEdit);
            const now = useDawStore.getState();
            if (
              accepted.queued &&
              now.projectPath === projectPath &&
              now.projectEpoch === projectEpoch &&
              previousTiming.current.identity === timingIdentity
            )
              setQueued(true);
            return;
          }
          outcome =
            action === "approve"
              ? await approveEdits(projectPath, [edit.id], false, true)
              : await rejectEdits(projectPath, [edit.id]);
        } catch (error) {
          // Once another suggestion is shown, the run itself announces it.
          if (fromBar && shownId.current === edit.id)
            useDawStore
              .getState()
              .announceStatus(errorMessage(error), { tone: "error" });
          throw error;
        }
        if (outcome.queued && outcome.landing) {
          finishPendingReview(capture, outcome);
          return;
        }
        const current = useDawStore.getState();
        if (
          current.projectPath !== projectPath ||
          current.projectEpoch !== projectEpoch ||
          previousTiming.current.identity !== timingIdentity ||
          current.selection !== selection
        )
          return;
        if (outcome.queued) {
          // Saved but not sent yet: keep the edit selected and say so.
          setQueued(true);
          if (fromBar) finishPendingReview(capture, outcome);
          return;
        }
        finishPendingReview(capture, outcome);
      });
    } finally {
      const now = useDawStore.getState();
      if (!fromBar && now.pendingDecisionInFlight === edit.id)
        now.setPendingDecisionInFlight(null);
    }
    return null;
  };

  useEffect(() => {
    if (
      enteredEdge &&
      settlement &&
      settlement.commandId === enteredEdge.commandId &&
      settlement.outcome === "applied"
    )
      setEnteredEdge(null);
  }, [settlement, enteredEdge]);

  useEffect(() => {
    setEnteredEdge(null);
  }, [timingIdentity, edit.source_start, edit.source_end]);

  const decideRef = useRef(runAction);
  useLayoutEffect(() => {
    decideRef.current = runAction;
  });
  useEffect(
    () =>
      registerPendingDecider(edit.id, (action) =>
        decideRef.current(action, true),
      ),
    [edit.id],
  );

  const currentTimingEdit = (capture: TimingCapture) => {
    const current = useDawStore.getState();
    const saved = current.project?.pending_edits.find(
      (item) => item.id === capture.editId,
    );
    return previousTiming.current.identity === capture.identity &&
      current.projectPath === capture.projectPath &&
      current.projectEpoch === capture.projectEpoch &&
      saved?.applied === false &&
      saved.track_id === capture.expected.track_id &&
      saved.type === capture.expected.type &&
      (saved.timebase ?? "source") === capture.expected.timebase
      ? saved
      : null;
  };

  const captureTiming = (): TimingCapture | null => {
    const current = useDawStore.getState();
    const saved = current.project?.pending_edits.find(
      (item) => item.id === edit.id,
    );
    if (
      !saved ||
      saved.exact_range ||
      saved.source_start == null ||
      saved.source_end == null
    )
      return null;
    const capture: TimingCapture = {
      projectPath,
      projectEpoch,
      editId: edit.id,
      identity: timingIdentity,
      expected: pendingEditBaseline(saved),
    };
    return currentTimingEdit(capture) &&
      saved.track_id === edit.track_id &&
      saved.type === edit.type &&
      (saved.timebase ?? "source") === (edit.timebase ?? "source") &&
      saved.source_start === edit.source_start &&
      saved.source_end === edit.source_end
      ? capture
      : null;
  };

  const saveTiming = async ({
    capture,
    start,
    end,
    snap,
    trackIds,
    entered,
  }: {
    capture: TimingCapture;
    start: number;
    end: number;
    snap: boolean;
    trackIds?: string[];
    entered?: Readonly<{ edge: "start" | "end"; value: number }>;
  }) => {
    await run(async () => {
      if (end < start || (entered && end === start))
        throw new Error("The end has to be after the start.");
      const result = await updatePendingEdit(
        capture.projectPath,
        capture.editId,
        start,
        end,
        snap,
        trackIds,
        capture.expected,
      );
      if (!currentTimingEdit(capture)) return;
      setQueued(result.queued, result.queued ? result.commandId : undefined);
      setEnteredEdge(
        result.queued && entered
          ? { ...entered, commandId: result.commandId }
          : null,
      );
    });
  };

  // A split has one time and a set of tracks, each saved as it is set.
  const commitSplit = async (value: number | null, trackIds?: string[]) => {
    if (timingBusy) return;
    const capture = captureTiming();
    if (!capture) return;
    const start = value ?? capture.expected.start;
    await saveTiming({ capture, start, end: start, snap: false, trackIds });
  };

  const commitEdge = async (edge: "start" | "end", value: number) => {
    const snap = snapActive(
      useDawStore.getState().snapEnabled,
      altHeld.current,
    );
    altHeld.current = false;
    if (timingBusy) return;
    const capture = captureTiming();
    if (!capture) return;
    const start = edge === "start" ? value : capture.expected.start;
    const end = edge === "end" ? value : capture.expected.end;
    await saveTiming({
      capture,
      start,
      end,
      snap,
      entered: { edge, value },
    });
  };

  const postAsk = async () => {
    const text = askBody.trim();
    if (!text) {
      setThreadError("Ask body is required");
      return;
    }
    setThreadError(null);
    await run(async () => {
      if (thread) {
        const ok = await reply(thread, text);
        if (ok) drafts.sent(edit.id, text);
        return;
      }
      const begun = askPlaces.get(askKey);
      const place = begun?.headId ? begun : placeNow(edit, isSplit);
      const { start: tlStart, end: tlEnd } = place;
      if (tlStart == null || tlEnd == null)
        throw new Error("This edit has no timeline position.");
      const signature = JSON.stringify([projectPath, edit.id, text]);
      const postKey = askAttempts.get(signature) ?? newPostKey();
      askAttempts.set(signature, postKey);
      const sent = await createComment(projectPath, {
        postKey,
        body: text,
        author: resolveCommentActor(author, role),
        timelineStart: tlStart,
        timelineEnd: tlEnd,
        trackIds: edit.track_ids ?? [edit.track_id],
        timelineSpans: place.spans,
        editDecisionId: edit.id,
        timesHeadId: place.headId,
      });
      askAttempts.delete(signature);
      askPlaces.delete(askKey);
      const token = shareTokenFromKey(projectPath);
      if (token && isKept(sent)) {
        useDawStore
          .getState()
          .announceStatus(keptLine("Comment", postWaitsFor(token)));
      }
      drafts.sent(edit.id, text);
      if (replyField.current) replyField.current.focus();
      else if (mayReply) focusReplyOnMount.current = true;
    });
  };

  const tlStart = edit.timeline_start ?? edit.source_start;
  const combinedError = error ?? threadError;

  const title =
    edit.exact_range || isSplit || isProposal
      ? `Pending ${pendingTypeLabel(edit.type).toLowerCase()}`
      : "Pending edit";
  const shownEdge = (edge: "start" | "end") =>
    enteredEdge?.edge === edge
      ? enteredEdge.value
      : edge === "start"
        ? edit.source_start
        : edit.source_end;
  const track = project?.tracks.find((t) => t.id === edit.track_id);
  const speaker = track && personOf(track, track.id);
  const length =
    isSplit || edit.source_start == null || edit.source_end == null
      ? null
      : formatSeconds(edit.source_end - edit.source_start);
  const time = [tlStart != null ? formatTimeMs(tlStart) : null, length]
    .filter(Boolean)
    .join(" · ");
  const words = pendingBarWords(edit);
  const barHasVerbs = verbsOnBar && actionBarOwnsPendingVerbs(edit, canApply);
  const inlineActions = !barHasVerbs && (canApply || edit.exact_range != null);
  const askComposer = {
    body: askBody,
    onBodyChange: (next: string) => {
      if (thread) typing(thread, askBody);
      else if (!next.trim()) askPlaces.delete(askKey);
      else if (!askPlaces.has(askKey))
        askPlaces.set(askKey, placeNow(edit, isSplit));
      drafts.setText(edit.id, next);
    },
    onSubmit: () => void postAsk(),
    state: busy || threadBusy ? ("posting" as const) : ("idle" as const),
    name: { value: author, onChange: setAuthor },
  };
  const shownError =
    refineError && refineCode === TRANSCRIPT_REFINE_REQUIRED_CODE
      ? REFINE_GATE_GUI_MESSAGE
      : combinedError;

  const reviewBlockedReason = waitingRoomTone
    ? ROOM_TONE_WAIT_LABEL
    : timingBusy || deciding
      ? BUSY_REASON
      : !canApply
        ? EXACT_RANGE_REVIEW_REASON
        : undefined;

  const renderTimingFields = () => {
    if (edit.exact_range)
      return (
        <p className="sys-decision-why sys-mono">
          {edit.exact_range.intervals
            .map((r) => `${formatTimeMs(r.start)} – ${formatTimeMs(r.end)}`)
            .join(" · ")}
        </p>
      );
    if (timelineOnly) {
      return <PendingProposalSummary edit={edit} />;
    }
    if (!canNudge)
      return (
        <p className="sys-decision-why sys-mono">
          {`${sourceTime(edit.source_start)} – ${sourceTime(edit.source_end)}`}
        </p>
      );
    const waitNote = (
      <div className="pending-timing-wait">{timingWait.note}</div>
    );
    if (isSplit)
      return (
        <div className="sys-decision-fields pending-timing-fields">
          <div className="sys-decision-field">
            <span>Cut time</span>
            <span id={pendingEditTimingFieldId(edit.id, "start")}>
              <ScrubField
                label="Cut time"
                subject={edit.id}
                value={edit.source_start}
                unit="s"
                step={0.01}
                decimals={6}
                min={0}
                readOnly={timingBusy}
                describedBy={timingNoteId}
                onCommit={(value) => void commitSplit(value)}
              />
            </span>
          </div>
          {waitNote}
          <div className="sys-decision-field">
            <span>Tracks</span>
            <TrackToggleRow
              label="Tracks"
              tracks={(project?.tracks ?? []).map((track) => ({
                id: track.id,
                label: track.label,
              }))}
              value={edit.track_ids ?? [edit.track_id]}
              disabled={timingBusy}
              describedBy={timingNoteId}
              onChange={(ids) => void commitSplit(null, ids)}
            />
          </div>
        </div>
      );
    return (
      <div className="sys-decision-fields pending-timing-fields">
        {(["start", "end"] as const).map((edge) => (
          <Fragment key={edge}>
            <div className="sys-decision-field">
              <span>{edge === "start" ? "Start" : "End"}</span>
              <span id={pendingEditTimingFieldId(edit.id, edge)}>
                <ScrubField
                  label={edge === "start" ? "Source start" : "Source end"}
                  subject={edit.id}
                  value={shownEdge(edge)}
                  unit="s"
                  step={0.01}
                  decimals={6}
                  min={0}
                  readOnly={timingBusy}
                  describedBy={timingNoteId}
                  onCommit={(value) => void commitEdge(edge, value)}
                />
              </span>
            </div>
            {edge === "start" ? waitNote : null}
          </Fragment>
        ))}
      </div>
    );
  };

  return (
    <aside className="inspector modifier-inspector pending-edit-inspector">
      <div className="modifier-body">
        {edit.exact_range && !canApply ? (
          <p className="ui-field-hint">{EXACT_RANGE_REVIEW_REASON}</p>
        ) : null}
        <DecisionCard
          layout="compact"
          kind={decisionKindOf(edit.kind)}
          title={title}
          time={time}
          speaker={speaker ? { name: speaker } : undefined}
          why={edit.why ?? pendingReasonLabel(edit.reason, edit.kind)}
          confidence={edit.cut_confidence ?? undefined}
          inlineActions={inlineActions}
          verb="approve"
          verbLabel={words.accept}
          keepLabel={words.reject}
          verbDisabledReason={reviewBlockedReason}
          verbReasonNoteId={timingNoteId}
          keepDisabledReason={reviewBlockedReason}
          onVerb={() => void runAction("approve")}
          onKeep={() => void runAction("reject")}
        >
          {renderTimingFields()}
        </DecisionCard>
        {!canNudge && noticeText ? (
          <p className="ui-field-hint" role="status">
            {noticeText}
          </p>
        ) : null}
        {!isShareProjectKey(projectPath) ? (
          <TranscriptRefineRecovery
            key={edit.id}
            projectPath={projectPath}
            error={refineError}
            errorCode={refineCode}
            onRecovered={() => {
              setError(null);
              useDawStore.getState().setPendingRefineGate(null);
            }}
          />
        ) : null}
        <section className="edit-ask" aria-label="Ask about this edit">
          <h3>Ask</h3>
          {thread ? (
            <div {...presenceAnchorProps(presenceAnchor("comment", thread.id))}>
              <CommentCard
                comment={commentCardOf(
                  thread,
                  thread.resolved,
                  project?.timeline_duration_sec ?? Number.NaN,
                )}
                pictureUrl={pictureAt(thread.timeline_start)}
                onSelectTime={(sec) => void seekTransport(sec, null)}
                onResolve={
                  canApply ? (next) => void resolve(thread, next) : undefined
                }
                onToggleAction={
                  canApply
                    ? (actionId, done) =>
                        void toggleAction(thread, actionId, done)
                    : undefined
                }
                reply={
                  mayReply
                    ? { ...askComposer, inputRef: setReplyField }
                    : undefined
                }
              />
            </div>
          ) : (
            <>
              <p className="inspector-body">
                Ask a question here before you approve or reject.
              </p>
              {mayAsk ? (
                <Composer
                  {...askComposer}
                  label="Your question"
                  placeholder="Ask for more context before deciding…"
                  submitLabel="Ask"
                />
              ) : null}
            </>
          )}
        </section>
      </div>
      {shownError ? (
        <div className="modifier-error">
          <InlineError message={shownError} />
        </div>
      ) : null}
      {tlStart != null ? (
        <PendingWarm projectPath={projectPath} editId={edit.id} />
      ) : null}
      {tlStart != null && !verbsOnBar ? (
        <footer className="modifier-footer">
          <PendingPreview
            edit={edit}
            projectPath={projectPath}
            seekSec={tlStart}
            mode={previewMode}
            onModeChange={setPreviewMode}
            onError={setThreadError}
          />
        </footer>
      ) : null}
    </aside>
  );
}
