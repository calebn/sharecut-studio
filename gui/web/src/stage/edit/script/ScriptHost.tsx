import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { fixTextAvailability } from "../../../commands/fixTextAvailability";
import { runPointerCommand } from "../../../commands/pointer";
import { tappedWordOf } from "../../../edit/tappedWord";
import { useTranscriptStaleNotice } from "../../../hooks/useTranscriptStaleNotice";
import {
  canApplyPass12,
  canIngestMedia,
  rangeEditMode,
} from "../../../shareMode";
import { FindBar, type FindBarHandle } from "../../../stages/edit/FindBar";
import { SpeakerPopover } from "../../../stages/edit/SpeakerPopover";
import { useDawStore } from "../../../state/dawStore";
import { playheadScrollRegistry } from "../../../state/playheadScrollRegistry";
import { ScriptPane, type ScriptPaneHandle } from "../../../system/ScriptPane";
import type {
  ScriptStatus,
  WordsSelection,
} from "../../../system/scriptPieces";
import { useCoachTip } from "../../../system/useCoachTip";
import { inspectorSheetPanel } from "../../../ui/compactSheet";
import { oneWordOf } from "../../../utils/rangeSelect";
import { useStableCallback } from "../../../utils/useStableCallback";
import { clearSelectionAction } from "../../hosts/clearSelectionAction";
import { SelectWordTip } from "./SelectWordTip";
import { scriptGuestOf } from "./scriptGuest";
import { scriptRevealOwed, useLinkedReveal } from "./useLinkedReveal";
import { useScriptCarets } from "./useScriptCarets";
import { useScriptFind } from "./useScriptFind";
import { useScriptFixText } from "./useScriptFixText";
import { useScriptModel, useStruckWords } from "./useScriptModel";
import { useScriptPlayback } from "./useScriptPlayback";
import { useScriptSeamRoll } from "./useScriptSeamRoll";
import { useScriptSelection } from "./useScriptSelection";
import { useScriptSpeaker } from "./useScriptSpeaker";
import { selectTranscriptLoading, useScriptStatus } from "./useScriptStatus";
import { useScriptUnsure } from "./useScriptUnsure";
import { useScriptWindow } from "./useScriptWindow";

function endAfterCut() {
  const { afterCut, setAfterCut } = useDawStore.getState();
  if (afterCut) setAfterCut(null);
}

export type ScriptHostProps = {
  /** Where the Script is drawn. Left out, it follows the shell. */
  layout?: "desktop" | "phone";
  status?: Extract<ScriptStatus, { kind: "outOfDate" }>;
  /** The empty state's "Transcribe this episode". */
  onTranscribe?: () => void;
  onFindTargetChange?: (target: HTMLButtonElement | null) => void;
  onHeaderClearChange?: (shown: boolean) => void;
};

/**
 * The Script: the project's transcript read, selected, fixed and searched
 * through the Script pane. It reads the store, builds the model and writes
 * the store only from handlers. What a person may do is set by which
 * callbacks the pane is given: the pane's `guest` label only names the role.
 */
export function ScriptHost({
  layout: layoutProp,
  status: statusProp,
  onTranscribe,
  onFindTargetChange,
  onHeaderClearChange,
}: ScriptHostProps) {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const stage = useDawStore((s) => s.stage);
  const pendingEditWordReveal = useDawStore((s) => s.pendingEditWordReveal);
  const pendingScriptShow = useDawStore((s) => s.pendingScriptShow);
  const guestMode = useDawStore((s) => s.guestMode);
  const capabilities = useDawStore((s) => s.shareCapabilities);
  const frozenReview = useDawStore((s) => s.frozenReview);
  const breakpoint = useDawStore((s) => s.shellBreakpoint);
  const loading = useDawStore(selectTranscriptLoading);
  const showCut = useDawStore((s) => s.showCutAwayUtterances);

  const mayFix = useDawStore((s) => fixTextAvailability(s).ok);
  const mayFixOnceLoaded = useDawStore((s) =>
    canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities),
  );
  const mode = rangeEditMode(projectPath, capabilities, frozenReview);
  const { model, texts, silent, unsure, hasWords } = useScriptModel();
  const mayIngest = canIngestMedia(projectPath, guestMode, capabilities);
  // Only a person who may add media starts a transcription from the empty state.
  const transcribe = mayIngest ? onTranscribe : undefined;
  const derived = useScriptStatus(hasWords, transcribe);
  const noticeShown = useTranscriptStaleNotice();
  const pane = useRef<ScriptPaneHandle>(null);
  const hostEl = useRef<HTMLDivElement>(null);
  const handFocusBack = useStableCallback(() => {
    const word = hostEl.current?.querySelector<HTMLElement>(
      ".sys-script-body [data-selected]",
    );
    if (word && inspectorSheetPanel()) word.focus();
    else pane.current?.focusFind();
  });
  const onUpdate = useStableCallback(() => {
    const row = hostEl.current?.querySelector(".sys-script-notice");
    const active = document.activeElement;
    if (!active || active === document.body || row?.contains(active)) {
      handFocusBack();
    }
    runPointerCommand("render.refreshMix", { subject: "transcript" });
  });
  const outOfDate = useMemo(
    () => ({ kind: "outOfDate", onUpdate }) as const,
    [onUpdate],
  );
  const status: ScriptStatus =
    derived.kind !== "ready"
      ? derived
      : (statusProp ?? (noticeShown ? outOfDate : derived));
  const ready = derived.kind === "ready";

  const bar = useRef<FindBarHandle>(null);
  const [said, setSaid] = useState("");
  const say = (message: string) => setSaid(message);

  const playback = useScriptPlayback(model, silent);
  const owed = useRef<() => boolean>(() => false);
  const revealOwed = useCallback(() => owed.current(), []);
  const win = useScriptWindow(model, pane, hostEl, {
    playKey: playback.playKey,
    playing: playback.playing,
    playheadWord: playback.playheadWord,
    following: playback.following,
    revealOwed,
  });
  const { scrollTo } = win;
  const struck = useStruckWords(win.turns);
  // Asked for from another stage: the timeline has measured by now, so a
  // yielding Script opens in Script focus before any reveal scrolls it. Only
  // loading words defer it; an empty Script must not open itself much later.
  useEffect(() => {
    if (!pendingScriptShow || stage !== "edit" || derived.kind === "loading")
      return;
    const store = useDawStore.getState();
    store.setPendingScriptShow(false);
    store.showScript();
  }, [pendingScriptShow, derived.kind, stage]);
  useEffect(() => {
    const request = pendingEditWordReveal;
    if (
      request === null ||
      pendingScriptShow ||
      stage !== "edit" ||
      !ready ||
      loading === true ||
      pane.current === null
    )
      return;
    const store = useDawStore.getState();
    if (
      store.pendingEditWordReveal !== request ||
      store.stage !== "edit" ||
      store.projectPath !== projectPath ||
      store.projectEpoch !== projectEpoch
    )
      return;
    const index = model.indexOf(request);
    if (index === undefined) {
      store.consumeEditWordReveal(request);
      return;
    }
    if (!store.consumeEditWordReveal(request)) return;
    scrollTo(index, "center");
    if (request.focus) pane.current?.focusWord(index);
  }, [
    loading,
    model,
    pendingEditWordReveal,
    pendingScriptShow,
    projectEpoch,
    projectPath,
    ready,
    stage,
    scrollTo,
  ]);
  const jump = useScriptUnsure(model, texts, unsure, win.scrollTo, say);
  const fix = useScriptFixText(
    model,
    texts,
    pane,
    mayFix && loading !== true && ready,
    mayFixOnceLoaded && loading === true,
    say,
    jump,
  );
  const phone =
    (layoutProp ?? (breakpoint === "phone" ? "phone" : "desktop")) === "phone";
  const selection = useScriptSelection(
    model,
    mode !== "none",
    win.reached,
    // The Fix text field has the words; Select would act under it.
    phone && mode !== "none" && fix.editing === null,
  );
  useLayoutEffect(() => {
    owed.current = () =>
      scriptRevealOwed(
        model,
        selection.selection,
        playback.playheadWord,
        playback.wordAt,
      );
  });
  useLinkedReveal(
    model,
    selection.selection,
    playback.playheadWord,
    playback.wordAt,
    ready && loading !== true,
    win.reveal,
  );
  const handleTip = useCoachTip("selectionHandles");
  const onSelect = useStableCallback((next: WordsSelection) => {
    selection.onSelect?.(next);
    handleTip.show();
  });
  // Select on the dock sets the selection itself; it teaches the handles too.
  const showHandleTip = handleTip.show;
  useEffect(
    () =>
      useDawStore.subscribe((now, before) => {
        if (now.selection === before.selection) return;
        const tapped = tappedWordOf(before);
        const picked = oneWordOf(now.selection);
        if (
          tapped &&
          picked &&
          picked.trackId === tapped.trackId &&
          picked.sourceId === tapped.sourceId &&
          picked.wordIndex === tapped.wordIndex
        )
          showHandleTip();
      }),
    [showHandleTip],
  );
  const carets = useScriptCarets(model, selection.carets);
  const find = useScriptFind(model, bar, win.scrollTo, say);
  const seamRoll = useScriptSeamRoll(setSaid);
  const speaker = useScriptSpeaker(model, mayIngest && ready, say);

  const setFollowing = playback.onFollowChange;
  const changeFollow = useCallback(
    (follow: boolean) => {
      if (follow) pane.current?.clearScrollIntent();
      setFollowing(follow);
    },
    [setFollowing],
  );
  const backToPlayhead = () => {
    changeFollow(true);
    const word = playback.playing[0] ?? playback.playheadWord;
    if (word === undefined) return false;
    win.scrollTo(word, "center");
    return true;
  };
  useEffect(() => playheadScrollRegistry.register("script", backToPlayhead));

  const mayReplace = mayFix && ready && loading !== true;
  const mayCut = mode === "edit" && ready && loading !== true;

  const headerAction =
    fix.editing === null && mode !== "none"
      ? clearSelectionAction(selection.selection, pane)
      : undefined;
  const headerClear = mode !== "none" && selection.selection?.kind === "words";
  useLayoutEffect(() => {
    onHeaderClearChange?.(headerClear);
    return () => onHeaderClearChange?.(false);
  }, [headerClear, onHeaderClearChange]);

  return (
    <div ref={hostEl} style={{ display: "contents" }}>
      <ScriptPane
        ref={pane}
        turns={win.turns}
        struck={struck}
        status={status}
        layout={phone ? "phone" : "desktop"}
        playing={playback.playing}
        playheadWord={playback.playheadWord}
        selection={selection.selection}
        carets={carets}
        matches={find.matches}
        currentMatch={find.current}
        findStatus={find.status}
        findStatusKey={find.statusKey}
        editing={fix.editing}
        renderEditor={fix.renderEditor}
        showCutText={showCut}
        following={playback.following}
        guest={scriptGuestOf(projectPath, guestMode, mode, frozenReview)}
        unsureCount={unsure.length}
        headerAction={headerAction}
        findBar={
          find.open ? (
            <FindBar
              ref={bar}
              query={find.query}
              onQueryChange={find.setQuery}
              caseSensitive={find.caseSensitive}
              onCaseSensitiveChange={find.setCaseSensitive}
              count={find.matches.length}
              current={find.current}
              onNext={find.next}
              onPrevious={find.previous}
              onClose={find.closeBar}
              onSelectAll={mode === "none" ? undefined : find.selectAll}
              onCutAll={mayCut ? find.cutAll : undefined}
              replace={
                mayReplace
                  ? {
                      open: find.replaceOpen,
                      onOpenChange: find.setReplaceOpen,
                      text: find.replaceText,
                      onTextChange: find.setReplaceText,
                      onReplace: find.replaceOne,
                      oneReason: find.replaceOneReason,
                      onReplaceAll: find.replaceAll,
                    }
                  : undefined
              }
              returnFocus={handFocusBack}
            />
          ) : null
        }
        seamRoll={seamRoll}
        onCaret={selection.onCaret}
        onSelect={selection.onSelect && onSelect}
        handleHint={{
          text: handleTip.text,
          shown: handleTip.shown,
          onDismiss: handleTip.dismiss,
          onRelease: handleTip.release,
        }}
        onClearSelection={selection.onClearSelection}
        onDeleteBefore={selection.onDeleteBefore}
        onUnselectedSeamEscape={endAfterCut}
        onSeamSelect={selection.onSeamSelect}
        onSuggestionSelect={selection.onSuggestionSelect}
        onFixText={fix.onFixText}
        onSeek={playback.onSeek}
        onSeekTurn={playback.onSeekTurn}
        onSpeaker={speaker.onSpeaker}
        onFind={find.openBar}
        onFindTargetChange={onFindTargetChange}
        onNextUnsure={mode === "none" ? undefined : () => jump()}
        onPreviousUnsure={
          mode === "none" ? undefined : () => jump(undefined, "previous")
        }
        onShowCutTextChange={(show) =>
          useDawStore.getState().setShowCutAwayUtterances(show)
        }
        onFollowChange={changeFollow}
        onBackToPlayhead={backToPlayhead}
        onUserScroll={playback.onUserScroll}
      />
      {phone && mode !== "none" ? (
        <SelectWordTip ready={hasWords && loading !== true} />
      ) : null}
      {speaker.open ? (
        <SpeakerPopover
          people={speaker.open.people}
          currentId={speaker.open.currentId}
          onPick={speaker.onPick}
          onRename={speaker.onRename}
          onClose={speaker.onClose}
          {...(phone
            ? { form: "bottom" as const, open: true }
            : { anchorRef: speaker.open.anchor })}
        />
      ) : null}
      <div className="sr-only" role="status" aria-live="polite">
        {said}
      </div>
    </div>
  );
}
