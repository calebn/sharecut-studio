import {
  forwardRef,
  type ReactNode,
  useCallback,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useUserScrollIntent } from "../hooks/useUserScrollIntent";
import {
  isScriptReadOnlyGuest,
  type ScriptGuest,
} from "../stage/edit/script/scriptGuest";
import type { CoachHint } from "./CoachTip";
import { Cover } from "./Cover";
import { readingBodyHandlers } from "./readingBodyHandlers";
import { HandleHint } from "./ScriptHandleHint";
import { ScriptPaneHeader } from "./ScriptPaneHeader";
import { TurnView } from "./ScriptTurnView";
import { SelectionHandles } from "./SelectionHandles";
import { Skeleton } from "./Skeleton";
import { SystemIcon } from "./SystemIcon";
import {
  type ScriptCallbacks,
  type ScriptLive,
  SeamRollContext,
} from "./scriptLive";
import {
  continuesSpeaker,
  type FindHit,
  type ScriptCaret,
  type ScriptSelection,
  type ScriptSpan,
  type ScriptStatus,
  type ScriptTurn,
  stopContaining,
  type WordsSelection,
} from "./scriptPieces";
import {
  revealWithin,
  type ScriptPaneReadingPositionBinding,
  scrollWithin,
} from "./scriptReading";
import { selectionText } from "./scriptSelection";
import { useIsFrameShort } from "./useIsFrameShort";
import { useReadingBookmark } from "./useReadingBookmark";
import { useReadingViewport } from "./useReadingViewport";
import { useScriptActions } from "./useScriptActions";
import { useScriptAnnouncer } from "./useScriptAnnouncer";
import { focusable, useFocusKeeping, useScriptFocus } from "./useScriptFocus";
import { useScriptHandles } from "./useScriptHandles";
import { useScriptStopPlaces, useStalePlaces } from "./useScriptStopPlaces";
import { NO_CARETS, useScriptTurnModel } from "./useScriptTurnModel";

export type ScriptPaneHandle = {
  clearScrollIntent: () => void;
  /** Scroll the word into view. False when the pane does not show it, so the host should widen its window of turns. */
  scrollToWord: (index: number, block?: ScrollLogicalPosition) => boolean;
  revealWords: (first: number, last: number) => boolean;
  /** Put focus on the header's Find button, where the Find bar's focus goes when it closes or finishes a bulk verb. False when the pane draws no such button. */
  focusFind: () => boolean;
  /** Put focus on the word's stop, where Fix text hands it back when it closes. False when the pane does not show the word. */
  focusWord: (index: number) => boolean;
  wordStop: (index: number) => HTMLElement | null;
};

export type { ScriptGuest };

/**
 * Every callback is optional. A pane without them reads, and a header control
 * whose callback is missing is not drawn, which is how a guest's pane is made.
 *
 * The pane draws the turns it is given and keeps nothing about the rest of the
 * episode, so a host that virtualizes passes a window of turns whose word
 * indices are the episode's. Keyboard moves stop at the window's edge; the
 * host widens the window and uses `scrollToWord` to land on a word.
 *
 * Keys. The pane owns the keys it handles on its words, cut pills, suggested
 * runs and margin controls: the arrows, Home and End (alone, with Shift, and
 * Alt+Shift+Left or Right), Enter, F2 on a word when `onFixText` is given, and
 * Esc when something is selected and `onClearSelection` is given, or while a
 * drag runs. It calls `preventDefault()` and `stopPropagation()` on them, so
 * the window keymap never sees them: no playhead nudge on an arrow, no Home to
 * the start, no second Esc. Every other key, typing included, and any chord
 * with Ctrl or Cmd, reaches the keymap untouched. The host must not rebind a
 * key in that list for a script-focused context; when the list changes, the
 * keymap rows stay as they are.
 *
 * Pointer gestures (design-system element 14, `useScriptGestures`). The body
 * owns the browser's text selection (off) and the pointer: a mouse drag, a
 * touch long press then drag, Shift-click, a click that selects a word, a
 * triple-click that selects its sentence and a double-tap that asks for
 * Fix text. They need `onSelect`.
 *
 * Live region. The pane has the one polite region of the script. It says the
 * selection when it changes (once, on release, while a grip is dragged),
 * says "Selection cleared" when it clears, and speaks `findStatus`.
 */
export type ScriptPaneProps = ScriptCallbacks & {
  turns: readonly ScriptTurn[];
  status?: ScriptStatus;
  /** `phone` reads at 17/28 instead of 16/26. */
  layout?: "desktop" | "phone";
  /** The words under the playhead. Two tracks can speak at once. */
  playing?: number | readonly number[];
  playheadWord?: number;
  /** Words drawn struck and named "(cut)" while the host's transcript still has them. */
  struck?: readonly number[];
  selection?: ScriptSelection | null;
  carets?: readonly ScriptCaret[];
  /** Find hits, by their word indices, and which one is current. */
  matches?: readonly FindHit[];
  currentMatch?: number;
  /** What the pane's live region says about the search: the Find bar's count, for example "3 of 12" or "No matches". */
  findStatus?: string;
  /** Changes when the user steps to a match, so identical status text ("1 of 1") is spoken again. */
  findStatusKey?: number;
  /**
   * Fix text: the words in this span give way to `renderEditor`'s field. A
   * span that crosses turns gets one field, drawn in the first turn it
   * touches and given the whole span the field replaces; the later turns
   * show nothing there.
   */
  editing?: ScriptSpan | null;
  renderEditor?: (span: ScriptSpan) => ReactNode;
  /** Cut words show struck instead of collapsing into a pill. */
  showCutText?: boolean;
  /** The pane scrolls with the playhead. Off, "Back to playhead" shows. */
  following?: boolean;
  /** Optional reader location owned by the host across pane lifetimes. */
  readingPosition?: ScriptPaneReadingPositionBinding;
  /** Some lines are still being refreshed. The Script stays readable; assistive tech is told it is updating. */
  busy?: boolean;
  /** Retain the previous selection announcement while its words reload. */
  selectionRefreshing?: boolean;
  /**
   * A bar between the header and the turns: the Find bar. The host opens it on
   * Mod+F or on `onFind` and keeps its own state; the pane only gives it room.
   */
  findBar?: ReactNode;
  /** Draw the two grips on a words selection. On whenever `onSelect` is given. */
  handles?: boolean;
  /** The one-time tip beside the end grip. Drawn only while the grips are. */
  handleHint?: CoachHint;
  /** Names what the guest's link may do in the header. It gates nothing: the callbacks do. */
  guest?: ScriptGuest;
  /** The chip's count when `turns` is only a window of the transcript. */
  unsureCount?: number;
  headerAction?: ReactNode;
};

const NO_MATCHES: readonly FindHit[] = [];
const NOT_STRUCK: readonly number[] = [];
const READY: ScriptStatus = { kind: "ready" };

export const ScriptPane = forwardRef<ScriptPaneHandle, ScriptPaneProps>(
  function ScriptPane(
    {
      turns,
      status = READY,
      layout = "desktop",
      playing,
      playheadWord,
      struck = NOT_STRUCK,
      selection: selectionHost = null,
      carets = NO_CARETS,
      matches = NO_MATCHES,
      currentMatch,
      findStatus,
      findStatusKey,
      editing,
      renderEditor,
      showCutText = false,
      following = true,
      readingPosition,
      busy = false,
      selectionRefreshing = false,
      findBar,
      handles = true,
      handleHint,
      guest,
      unsureCount,
      onCaret,
      onSelect,
      onSelectionStart,
      onSelectionChange,
      onSelectionEnd,
      onFixText,
      onSeek,
      onPrimary,
      onClearSelection,
      onDeleteBefore,
      onUnselectedSeamEscape,
      onSeamSelect,
      seamRoll,
      onSuggestionSelect,
      onSeekTurn,
      onSpeaker,
      onFind,
      onFindTargetChange,
      headerAction,
      onNextUnsure,
      onPreviousUnsure,
      onShowCutTextChange,
      onFollowChange,
      onBackToPlayhead,
      onUserScroll,
    },
    ref,
  ) {
    const bodyRef = useRef<HTMLDivElement>(null);
    const headerActionRef = useRef<HTMLDivElement>(null);
    const registryRef = useRef(new Map<number, HTMLElement>());
    const marginRegistryRef = useRef(new Map<string, HTMLElement>());

    const {
      handlers: scrollHandlers,
      isUserScroll,
      clear: clearScrollIntent,
    } = useUserScrollIntent();
    const selectionViewportRef = useRef<"idle" | "active">("idle");
    const findButton = useRef<HTMLButtonElement>(null);
    const attachFind = useCallback(
      (target: HTMLButtonElement | null) => {
        findButton.current = target;
        onFindTargetChange?.(target);
      },
      [onFindTargetChange],
    );
    /** The words a handle drag started from, put back by Esc. Null when the grip was taken with no words selected, or once Esc cancelled the drag; either way the rest of the drag is ignored. */
    const grabbedRef = useRef<WordsSelection | null>(null);

    /** The selection a pointer gesture is making; it stands in for the prop until the gesture ends. */
    const [draft, setDraft] = useState<WordsSelection | null>(null);

    const selectionProp = draft ?? selectionHost;
    const selKind = selectionProp?.kind;
    const selAnchor =
      selectionProp?.kind === "words" ? selectionProp.anchor : -1;
    const selHead = selectionProp?.kind === "words" ? selectionProp.head : -1;
    const selId =
      selectionProp && selectionProp.kind !== "words" ? selectionProp.id : "";
    const selection = useMemo<ScriptSelection | null>(() => {
      if (selKind === "words") {
        return { kind: "words", anchor: selAnchor, head: selHead };
      }
      return selKind ? { kind: selKind, id: selId } : null;
    }, [selKind, selAnchor, selHead, selId]);

    const editStart = editing?.start;
    const canSeekTurn = onSeekTurn !== undefined;
    const canSpeaker = onSpeaker !== undefined;
    const bodyShown = status.kind !== "empty" && status.kind !== "loading";
    const {
      span,
      piecesByTurn,
      editTurn,
      editSlot,
      stops,
      stopPos,
      ranges,
      markTurns,
      margin,
      marginAt,
      unsure,
      playingList,
      playingByTurn,
      struckByTurn,
      selectionByTurn,
      ownCaret,
      caretsByTurn,
      foundByTurn,
      summary,
    } = useScriptTurnModel({
      turns,
      showCutText,
      editing,
      playing,
      struck,
      selection,
      carets,
      matches,
      currentMatch,
      canSeekTurn,
      canSpeaker,
      skipUnsure: unsureCount !== undefined,
    });

    const liveRef = useRef<ScriptLive>({
      stops,
      stopPos,
      margin,
      marginAt,
      selection,
      ownCaret,
      turns,
      showCutText,
      props: {},
    });
    useLayoutEffect(() => {
      liveRef.current = {
        stops,
        stopPos,
        margin,
        marginAt,
        selection,
        ownCaret,
        turns,
        showCutText,
        props: {
          onCaret,
          onSelect,
          onSelectionStart,
          onSelectionChange,
          onSelectionEnd,
          onFixText,
          onUserScroll,
          onSeek,
          onPrimary,
          onClearSelection,
          onDeleteBefore,
          onUnselectedSeamEscape,
          onSeamSelect,
          onSuggestionSelect,
          onSeekTurn,
          onSpeaker,
          onNextUnsure,
          onPreviousUnsure,
        },
      };
    });

    const { measure, stale } = useScriptStopPlaces({
      bodyRef,
      registryRef,
      liveRef,
    });

    const bookmark = useReadingBookmark({
      bodyRef,
      registryRef,
      liveRef,
      readingPosition,
    });
    const {
      attachBody,
      readingPositionRef,
      captureReadingPosition,
      acceptOwnScroll,
    } = bookmark;
    const focus = useScriptFocus({
      registryRef,
      turns,
      stops,
      stopPos,
      ownCaret,
      playingList,
      readingPosition,
      readingPositionRef,
      captureReadingPosition,
    });
    const { setFocused, tabStop, focusInternally, focusStop } = focus;

    const actions = useScriptActions({
      bodyRef,
      registryRef,
      marginRegistryRef,
      liveRef,
      selectionViewportRef,
      selectionHost,
      gesturesActive: onSelect !== undefined && bodyShown,
      setDraft,
      setFocused,
      focusStop,
      focusInternally,
      measure,
      captureReadingPosition,
    });

    useImperativeHandle(
      ref,
      () => ({
        clearScrollIntent,
        scrollToWord: (index, block = "nearest") => {
          const stop = stopContaining(liveRef.current.stops, index);
          const el = stop ? registryRef.current.get(stop.start) : undefined;
          const body = bodyRef.current;
          if (el && body) {
            const before = body.scrollTop;
            scrollWithin(body, el, block);
            acceptOwnScroll(body, before);
          }
          return el !== undefined;
        },
        revealWords: (first, last) => {
          const { stops } = liveRef.current;
          const from = stopContaining(stops, first);
          const to = stopContaining(stops, last);
          const startEl = from
            ? registryRef.current.get(from.start)
            : undefined;
          const endEl = to ? registryRef.current.get(to.start) : undefined;
          const body = bodyRef.current;
          if (!startEl || !body) return false;
          const before = body.scrollTop;
          revealWithin(body, startEl, endEl);
          acceptOwnScroll(body, before);
          return true;
        },
        focusFind: () => {
          findButton.current?.focus();
          return findButton.current !== null;
        },
        focusWord: (index) => {
          const stop = stopContaining(liveRef.current.stops, index);
          const el = stop
            ? focusable(registryRef.current.get(stop.start))
            : null;
          focusInternally(el);
          return el != null;
        },
        wordStop: (index) => {
          const stop = stopContaining(liveRef.current.stops, index);
          return (
            (stop && focusable(registryRef.current.get(stop.start))) || null
          );
        },
      }),
      [clearScrollIntent, focusInternally, acceptOwnScroll],
    );

    const { reconcileViewport, isHeld } = useReadingViewport({
      bookmark,
      bodyRef,
      registryRef,
      liveRef,
      selectionViewportRef,
      grabbedRef,
      turns,
      bodyShown,
      readingPosition,
      isUserScroll,
    });
    useFocusKeeping({
      bodyRef,
      registryRef,
      readingPositionRef,
      captureReadingPosition,
      bodyShown,
      editStart,
      stops,
      focus,
    });
    const headerInBody = () => [
      ...(bodyRef.current?.querySelectorAll(
        ":scope > .sys-script-chrome, :scope > .sys-edit-find",
      ) ?? []),
    ];
    useStalePlaces({
      bodyRef,
      headerInBody,
      stale,
      piecesByTurn,
      layout,
      carets,
      bodyShown,
    });

    const selecting = draft !== null;
    const { dragging, handlesShown, places, grips } = useScriptHandles({
      bodyRef,
      headerInBody,
      registryRef,
      liveRef,
      grabbedRef,
      measure,
      captureReadingPosition,
      stops,
      span,
      piecesByTurn,
      layout,
      enabled: handles && onSelect !== undefined && bodyShown && !selecting,
      handleHint,
    });
    const spoken = useScriptAnnouncer({
      summary,
      dragging,
      selecting,
      selectionRefreshing,
      findStatus,
      findStatusKey,
    });

    // On a phone the header would hold only the caption and the follow pin:
    // the Role chip says what the link allows, and scrolling stops following
    // (Back to playhead returns). A Viewer keeps the caption, as one line. A
    // guest who may select keeps the header, without the label, so Clear
    // selection has its slot and the row never wraps when a selection starts.
    const phoneGuest = guest !== undefined && layout === "phone";
    const readable =
      status.kind === "ready" ||
      status.kind === "transcribing" ||
      status.kind === "outOfDate";
    const showHeader = readable && (!phoneGuest || onSelect !== undefined);
    const captionOnly = readable && phoneGuest && isScriptReadOnlyGuest(guest);
    const guestLabelId = useId();
    const shortFrame = useIsFrameShort();
    const describedBy =
      guest && ((showHeader && !phoneGuest) || captionOnly)
        ? guestLabelId
        : undefined;

    if (status.kind === "empty") {
      return (
        <section
          className="sys-script"
          aria-label="Script"
          data-layout={layout}
        >
          <Cover
            size="region"
            glyph="file-plus"
            title="No transcript yet"
            primary={
              status.onTranscribe
                ? {
                    label: "Transcribe this episode",
                    onClick: status.onTranscribe,
                  }
                : undefined
            }
          >
            {status.onTranscribe
              ? "Transcribe this episode to edit it by reading."
              : "This episode has no transcript yet."}
          </Cover>
        </section>
      );
    }

    const unsureShown = unsureCount ?? unsure;
    const headerInline = shortFrame && status.kind !== "loading";
    const scriptHeader = (
      <ScriptPaneHeader
        wrapChrome={headerInline}
        captionOnly={captionOnly}
        guest={guest}
        guestLabelId={guestLabelId}
        showHeader={showHeader}
        phoneGuest={phoneGuest}
        headerAction={headerAction}
        headerActionRef={headerActionRef}
        onFind={onFind}
        attachFind={attachFind}
        unsureShown={unsureShown}
        onNextUnsure={onNextUnsure}
        onShowCutTextChange={onShowCutTextChange}
        showCutText={showCutText}
        onFollowChange={onFollowChange}
        following={following}
        captureReadingPosition={captureReadingPosition}
        status={status}
      />
    );
    const top = (
      <>
        {scriptHeader}
        {findBar}
      </>
    );

    return (
      <section
        className="sys-script"
        aria-label="Script"
        aria-describedby={describedBy}
        aria-busy={busy || undefined}
        data-layout={layout}
        data-handle-grabbed={dragging || undefined}
      >
        {headerInline ? null : top}
        {status.kind === "loading" ? (
          <Skeleton
            rows={6}
            elapsedMs={status.elapsedMs}
            onRetry={status.onRetry}
          />
        ) : (
          <div
            className="sys-script-body"
            role="presentation"
            data-selecting={selecting ? "" : undefined}
            ref={attachBody}
            onCopy={(event) => {
              if (
                event.target instanceof Element &&
                event.target.closest("input, textarea")
              ) {
                return;
              }
              const text = selectionText(
                liveRef.current.turns,
                liveRef.current.selection,
                liveRef.current.showCutText,
              );
              if (text === "") return;
              event.clipboardData.setData("text/plain", text);
              event.preventDefault();
            }}
            {...(readingPosition == null
              ? scrollHandlers
              : readingBodyHandlers({ reconcileViewport, isHeld }))}
            onScroll={() => reconcileViewport({ kind: "scroll" })}
          >
            {headerInline ? top : null}
            <SeamRollContext.Provider value={seamRoll}>
              {turns.map((turn, turnIndex) => {
                const { lo, hi } = ranges[turnIndex] ?? { lo: -1, hi: -1 };
                return (
                  <TurnView
                    key={turn.id}
                    turn={turn}
                    pieces={piecesByTurn[turnIndex] ?? []}
                    continued={continuesSpeaker(turn, turns[turnIndex - 1])}
                    playing={playingByTurn[turnIndex] ?? []}
                    struck={struckByTurn[turnIndex] ?? NOT_STRUCK}
                    selection={selectionByTurn[turnIndex] ?? null}
                    selectedCut={
                      selection?.kind === "cut" &&
                      markTurns.get(`cut:${selection.id}`)?.has(turnIndex)
                        ? selection.id
                        : undefined
                    }
                    selectedSuggestion={
                      selection?.kind === "suggestion" &&
                      markTurns
                        .get(`suggestion:${selection.id}`)
                        ?.has(turnIndex)
                        ? selection.id
                        : undefined
                    }
                    carets={caretsByTurn[turnIndex] ?? []}
                    found={foundByTurn[turnIndex] ?? []}
                    tabStop={tabStop >= lo && tabStop <= hi ? tabStop : -1}
                    renderEditor={
                      turnIndex === editTurn ? renderEditor : undefined
                    }
                    editSlot={turnIndex === editTurn ? editSlot : null}
                    canSeekTurn={canSeekTurn}
                    canSpeaker={canSpeaker}
                    actions={actions}
                  />
                );
              })}
            </SeamRollContext.Provider>
            {status.kind === "transcribing" && status.notYet ? (
              <p className="sys-script-notyet">
                Not transcribed yet · {status.notYet}
              </p>
            ) : null}
            {handlesShown && places ? (
              <SelectionHandles
                start={places.start}
                end={places.end}
                {...grips}
              />
            ) : null}
          </div>
        )}
        {handlesShown && places && handleHint?.shown ? (
          <HandleHint
            hint={handleHint}
            places={places}
            body={bodyRef}
            exclude={headerActionRef}
          />
        ) : null}
        <div className="sr-only" role="status" aria-live="polite">
          {spoken}
        </div>
        {!following &&
        (playingList.length > 0 || playheadWord !== undefined) &&
        onBackToPlayhead ? (
          <button
            type="button"
            className="sys-script-back"
            onClick={onBackToPlayhead}
          >
            <SystemIcon name="locate-fixed" size={14} />
            Back to playhead
          </button>
        ) : null}
      </section>
    );
  },
);
