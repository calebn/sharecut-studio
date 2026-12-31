import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useSyncExternalStore,
} from "react";
import { useShallow } from "zustand/react/shallow";
import {
  EXPORT_CANCELLING_REASON,
  EXPORT_STARTING_REASON,
} from "../../commands/bounceRunnerHandle";
import { barModelOf, editFactsOf, runEditVerb } from "../../commands/editVerbs";
import { selectionAnchor } from "../../commands/timelineReveal";
import { clipBleedSession } from "../../edit/clipBleedSession";
import {
  cutClosesTime,
  isScriptRange,
  makeRangeTarget,
  markScriptRange,
} from "../../edit/rangeSelection";
import { useRoomToneWaitIds } from "../../services/offlineQueue/offlineAttention";
import { useDawStore } from "../../state/dawStore";
import { ActionBar, SelectionCount } from "../../system/ActionBar";
import { SPLIT_OPTIONS_ARG } from "../../system/actionBarSlots";
import type { BarId } from "../../system/editActionSets";
import { ScopeChip } from "../../system/ScopeChip";
import { SelectionObject } from "../../system/SelectionObject";
import { SystemIcon } from "../../system/SystemIcon";
import type { MoreOnMount } from "../../system/useActionMoreRequest";
import { isLowConfidenceWord } from "../../transcript/lowConfidence";
import type { ExactRangeTarget, Selection } from "../../types/project";
import { CloseButton } from "../../ui/CloseButton";
import { CommandButton } from "../../ui/CommandButton";
import { dialogueTrackIds } from "../../utils/bladeTracks";
import { oneWordOf } from "../../utils/rangeSelect";
import { toastCopy } from "../../utils/toastCatalog";
import { findTranscriptWord } from "../../utils/transcript";
import { useBounceRun } from "../hosts/bounceRunnerContext";
import { scopeOf } from "./barScope";
import { useTrackActionsInTools } from "./compactTrackActions";
import { ExportRangeOptions } from "./ExportRangeOptions";
import { inspectorHeading, inspectorShortName } from "./inspectorHeading";
import { useSelectionAnchor } from "./useSelectionAnchor";

const EXPORT_OPTIONS = "Export options";
const noBleedSubscription = () => () => {};
const noBleedSnapshot = () => null;

type EditActionBarForm = "floating" | "dock";

/** What the scope chip goes back to: the narrower tracks, and the Script words picked. */
type NarrowScope = {
  tracks: readonly string[] | null;
  words: ExactRangeTarget | null;
};

const sameSpans = (a: ExactRangeTarget, b: ExactRangeTarget) =>
  JSON.stringify(a.intervals) === JSON.stringify(b.intervals);

function toggleRangeScope(narrow: { current: NarrowScope }) {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (selection?.kind !== "range" || !s.project) return;
  const held = selection.target.track_ids;
  const everyone = dialogueTrackIds(s.project.tracks);
  const wide = everyone.every((id) => held.includes(id));
  const next = wide ? (narrow.current.tracks ?? held.slice(0, 1)) : everyone;
  if (!wide) narrow.current.tracks = held;
  const picked = narrow.current.words;
  const words =
    picked && sameSpans(picked, selection.target)
      ? picked
      : isScriptRange(selection)
        ? selection.target
        : null;
  narrow.current.words = words;
  const target = makeRangeTarget(s.project, selection.target.intervals, [
    ...next,
  ]);
  if (target) {
    const taken = { kind: "range", target } as const;
    // Without a speaker whose words were picked it is a plain range: its Cut
    // leaves a gap, so the speaker left out keeps their words.
    if (words?.track_ids.every((id) => target.track_ids.includes(id)))
      markScriptRange(taken, s.projectPath);
    s.setSelection(taken, null);
  } else
    s.announceStatus(toastCopy("range.noAudioOnTracks"), {
      tone: "error",
    });
}

function focusOwnerOf(
  selection: Selection,
  root: HTMLElement | null,
): HTMLElement | null {
  const scope: ParentNode = root ?? document;
  if (
    !root &&
    (selection?.kind === "transcriptRange" || selection?.kind === "range")
  )
    return scope.querySelector<HTMLElement>(".sys-script-body [data-selected]");
  if (selection?.kind === "clip")
    return scope.querySelector<HTMLElement>(
      `[data-clip-id="${CSS.escape(selection.id)}"] .clip-hit`,
    );
  if (selection?.kind === "seam")
    return scope.querySelector<HTMLElement>(
      `[data-lane-seam-id="${CSS.escape(selection.id)}"] .sys-seam-hit`,
    );
  if (selection?.kind === "appliedMute")
    return (
      scope.querySelector<HTMLElement>(
        `.lane-row[data-track-id="${CSS.escape(selection.trackId)}"] [data-applied-mute-id="${CSS.escape(selection.id)}"] .applied-mute-hit`,
      ) ??
      scope.querySelector<HTMLElement>(
        `[data-applied-mute-id="${CSS.escape(selection.id)}"] .applied-mute-hit`,
      )
    );
  return null;
}

function ClearButton({
  floating,
  selection,
  root,
  onCleared,
}: {
  floating: boolean;
  selection: Selection;
  root: HTMLElement | null;
  onCleared?: () => void;
}) {
  const keepFocus = () => {
    onCleared?.();
    const owner = focusOwnerOf(selection, root);
    queueMicrotask(() => {
      const target = owner?.isConnected ? owner : root;
      if (!target?.isConnected) return;
      if (target === root && !target.hasAttribute("tabindex"))
        target.tabIndex = -1;
      target.focus({ preventScroll: true });
    });
  };
  return (
    <CommandButton
      commandId="edit.clearSelection"
      args={{ from: "bar" }}
      bare
      className={
        floating ? "sys-icon-btn sys-actions-icon" : "sys-actions-dock-btn"
      }
      aria-label="Clear selection"
      tip="Clear selection"
      onClick={keepFocus}
    >
      <SystemIcon name="x" size={floating ? 16 : 20} />
      {floating ? null : <span className="sys-actions-dock-label">Clear</span>}
    </CommandButton>
  );
}

/**
 * Brings the selection's anchor back into the timeline. The floating bar shows
 * it only while pinned; the dock, which has no pin state, shows it whenever its
 * anchor is drawn and Clear or Close holds the slot it rides in.
 */
function RevealButton({
  floating,
  label,
}: {
  floating: boolean;
  label: "Show edit" | "Show selection";
}) {
  // The bar drops this button the moment the anchor is back in view, with
  // focus on it; focus goes to the next control, never to the page.
  useLayoutEffect(
    () => () => {
      const active = document.activeElement;
      if (!active?.hasAttribute("data-reveal-selection")) return;
      const bar = active.closest<HTMLElement>(".sys-actions");
      // Clear or Close; with neither, the bar's first other enabled control.
      const next =
        bar?.querySelector<HTMLElement>(
          '[aria-label="Clear selection"], [data-inspector-close]',
        ) ??
        bar?.querySelector<HTMLElement>(
          "button:not([data-reveal-selection]):not([disabled]):not([aria-disabled=true])",
        );
      next?.focus({ preventScroll: true });
    },
    [],
  );
  return (
    <CommandButton
      commandId="view.revealSelection"
      bare
      className={
        floating ? "sys-icon-btn sys-actions-reveal" : "sys-actions-dock-btn"
      }
      aria-label={label}
      tip={label}
      data-reveal-selection=""
    >
      <SystemIcon name="locate" size={floating ? 16 : 20} />
      {floating ? (
        <span>{label}</span>
      ) : (
        // The dock's 48 px slot holds only the short word; the name stays whole.
        <span className="sys-actions-dock-label">Show</span>
      )}
    </CommandButton>
  );
}

function EditActionBarImpl({
  form,
  wrap,
  root,
  onRan,
  inInspector = false,
  clear = false,
  revealWhenPinned = false,
  onCleared,
  onClose,
  moreOnMount,
}: {
  form: EditActionBarForm;
  wrap?: boolean;
  root: HTMLElement | null;
  moreOnMount?: MoreOnMount;
  onRan?: (id: BarId) => void;
  /** The dock of the open Inspector sheet, whose own grip stands for Inspect. */
  inInspector?: boolean;
  clear?: boolean;
  revealWhenPinned?: boolean;
  onCleared?: () => void;
  onClose?: () => void;
}) {
  const {
    selection,
    project,
    projectPath,
    shareCapabilities,
    frozenReview,
    moreRequest,
    tappedWord,
  } = useDawStore(
    useShallow((s) => ({
      selection: s.selection,
      project: s.project,
      projectPath: s.projectPath,
      shareCapabilities: s.shareCapabilities,
      frozenReview: s.frozenReview,
      moreRequest: s.moreRequest,
      tappedWord: s.tappedWord,
    })),
  );
  const gates = useDawStore(
    useShallow((s) => ({
      guestMode: s.guestMode,
      rangeBusy: s.rangeBusy,
      joinMutationInFlight: s.joinMutationInFlight,
      pendingDecisionInFlight: s.pendingDecisionInFlight,
      pendingRetimeInFlight: s.pendingRetimeInFlight,
      sessionRegion: s.sessionRegion,
      activityJob: s.activityJob,
      programSession: s.programSession,
    })),
  );
  const composing = useDawStore((s) => s.commentDraft !== null);
  // Re-renders when a suggestion starts or stops waiting for room tone, which holds its verbs.
  useRoomToneWaitIds(useDawStore((s) => s.projectPath));
  const floating = form === "floating";
  // While a review shows a shot, its row in the Program bar has these buttons.
  const inReview = useDawStore(
    (s) =>
      s.selection?.kind === "shot" &&
      s.selection.id === s.programSession?.reviewShotId,
  );
  const trackInTools = useTrackActionsInTools() && selection?.kind === "track";
  const suppressFloating = floating && (trackInTools || inReview);
  const facts = useMemo(
    () =>
      editFactsOf({
        selection,
        project,
        projectPath,
        shareCapabilities,
        frozenReview,
        tappedWord,
      }),
    [
      selection,
      project,
      projectPath,
      shareCapabilities,
      frozenReview,
      tappedWord,
    ],
  );
  useSyncExternalStore(
    selection?.kind === "bleedAttenuation"
      ? clipBleedSession.subscribe
      : noBleedSubscription,
    selection?.kind === "bleedAttenuation"
      ? clipBleedSession.getSnapshot
      : noBleedSnapshot,
    noBleedSnapshot,
  );
  const run = useBounceRun();
  const exporting = run.kind === "running";
  const cancelReason =
    run.kind !== "running"
      ? null
      : run.jobId === null
        ? EXPORT_STARTING_REASON
        : run.cancelling
          ? EXPORT_CANCELLING_REASON
          : null;
  const model = facts
    ? barModelOf(
        facts,
        { ...useDawStore.getState(), ...gates },
        exporting,
        cancelReason,
      )
    : null;
  const items = model?.items.map((item) =>
    item.id === "export"
      ? {
          ...item,
          split: { label: EXPORT_OPTIONS, content: <ExportRangeOptions /> },
        }
      : item,
  );
  // The phone dock has no root of its own: it finds its anchor in the page.
  const anchor = useSelectionAnchor(
    root ?? (floating ? null : document.body),
    selection,
    facts !== null && facts.kind !== "playhead",
  );
  useEffect(() => {
    selectionAnchor.set(anchor.ref);
    return () => selectionAnchor.release(anchor.ref);
  }, [anchor.ref]);
  const { pinned } = anchor;
  const revealLabel =
    selection?.kind === "pending" ? "Show edit" : "Show selection";
  const announceLabel = useRef(revealLabel);
  announceLabel.current = revealLabel;
  useEffect(() => {
    // The effect runs when `pinned` changes: this is the attached to pinned
    // crossing, and returning to view says nothing.
    if (!floating) return;
    const state = useDawStore.getState();
    const message = toastCopy("edit.returnToPinned", announceLabel.current);
    if (pinned && !suppressFloating) {
      state.announceStatus(message);
      return;
    }
    const shown = state.feedbackToast;
    if (shown?.message === message) state.dismissFeedbackToast(shown.id);
  }, [pinned, floating, suppressFloating]);
  const narrow = useRef<NarrowScope>({ tracks: null, words: null });
  const factsRef = useRef(facts);
  useEffect(() => {
    factsRef.current = facts;
  }, [facts]);
  const refocusAfterSelect = useRef<{ bar: Element; button: Element } | null>(
    null,
  );
  useLayoutEffect(() => {
    const held = refocusAfterSelect.current;
    if (!held || held.button.isConnected) return;
    refocusAfterSelect.current = null;
    if (document.activeElement !== document.body) return;
    const enabled = "button:not([disabled]):not([aria-disabled=true])";
    const next =
      held.bar.querySelector<HTMLElement>(`${enabled}[data-verb="hear"]`) ??
      held.bar.querySelector<HTMLElement>(enabled);
    next?.focus({ preventScroll: true });
  });
  const onVerb = useCallback(
    (id: BarId, arg?: string) => {
      const live = factsRef.current;
      const button = document.activeElement;
      const bar = button?.closest(".sys-actions");
      if (id === "selectWord" && button && bar)
        refocusAfterSelect.current = { bar, button };
      if (live) void runEditVerb(id, live, arg);
      // Options opens a nested sheet; it has not run the action. Keep the
      // folded Tools parent mounted until the user runs an actual verb.
      if (id !== "export" || arg !== SPLIT_OPTIONS_ARG) onRan?.(id);
    },
    [onRan],
  );

  if (suppressFloating || !facts || !model || !project) return null;
  if (composing && !floating && !inInspector) return null;
  if (floating && !anchor.present) return null;
  if (!model.items.length && !model.primary) return null;

  const scope = scopeOf(facts, project);
  const kindLeading =
    model.leading === "scope" ? (
      <ScopeChip
        tracks={scope.tracks}
        all={scope.all}
        ripple={cutClosesTime(selection)}
        onToggle={
          facts.role !== "readOnly" && facts.kind === "range"
            ? () => toggleRangeScope(narrow)
            : undefined
        }
      />
    ) : model.leading === "count" ? (
      <SelectionCount count={facts.count} />
    ) : undefined;
  const wordTarget = oneWordOf(selection);
  const word =
    !floating && wordTarget
      ? findTranscriptWord(
          project,
          wordTarget.trackId,
          wordTarget.wordIndex,
          wordTarget.sourceId,
        )
      : null;
  const wordText = word?.text.trim() ?? "";
  const named = wordText !== "";
  const cue =
    !floating && !inInspector && items?.some((i) => i.id === "inspect");
  const leading =
    !floating && selection ? (
      <>
        <SelectionObject
          icon={inspectorHeading(selection, project).icon}
          name={named ? wordText : inspectorShortName(selection, project)}
          tip={
            named && word && isLowConfidenceWord(word)
              ? `${wordText}, low confidence`
              : undefined
          }
          dot={
            named && word
              ? isLowConfidenceWord(word)
                ? "unsure"
                : "sure"
              : undefined
          }
          onInspect={cue ? () => onVerb("inspect") : undefined}
        />
        {model.leading === "count" ? null : kindLeading}
      </>
    ) : (
      kindLeading
    );

  const end =
    inInspector && onClose ? (
      <CloseButton
        className="sys-actions-dock-btn"
        data-inspector-close=""
        onClick={onClose}
      />
    ) : clear && selection ? (
      <ClearButton
        floating={floating}
        selection={selection}
        root={root}
        onCleared={onCleared}
      />
    ) : undefined;
  // On the dock it rides in Clear's or Close's slot, so it never costs a verb its place.
  // The phone seeks to an edit's timeline time; one with none has nowhere to go.
  const placeless =
    selection?.kind === "pending" &&
    project.pending_edits.find((e) => e.id === selection.id)?.timeline_start ==
      null;
  const reveal =
    (floating || revealWhenPinned
      ? pinned
      : anchor.present && end !== undefined && !placeless) && selection ? (
      <RevealButton floating={floating} label={revealLabel} />
    ) : null;
  const trailing =
    reveal || end ? (
      <>
        {reveal}
        {end}
      </>
    ) : undefined;

  return (
    <ActionBar
      placement={
        floating
          ? {
              form: "floating",
              anchorRef: anchor.ref,
              exclusion: anchor.exclusion,
              moves: anchor.moves,
              clearTop: anchor.clearTop,
              rect: anchor.rect,
              placer: anchor.placer,
              avail: anchor.avail,
              clearStart: anchor.clearStart,
              pinned,
            }
          : { form: "dock", wrap }
      }
      ariaLabel={floating ? "Selection actions" : "Edit actions"}
      leading={leading}
      items={
        inInspector
          ? (items ?? []).filter((item) => item.id !== "inspect")
          : (items ?? [])
      }
      more={model.more}
      primary={model.primary ?? undefined}
      trailing={trailing}
      leadingSlots={model.leading === "scope" ? 1 : 0}
      trailingSlots={!floating && reveal ? 1 : 0}
      reserveEnd={inInspector}
      moreRequest={moreRequest}
      moreOnMount={moreOnMount}
      onVerb={onVerb}
    />
  );
}

export const EditActionBar = memo(EditActionBarImpl);
