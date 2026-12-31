import { useCallback, useEffect, useMemo, useRef } from "react";
import {
  useScriptWindow,
  WINDOW_LIMIT,
} from "../../stage/edit/script/useScriptWindow";
import { clearSelectionAction } from "../../stage/hosts/clearSelectionAction";
import type { GuestScriptModel } from "../../stage/hosts/guestScript";
import { Cover } from "../../system/Cover";
import {
  type ScriptGuest,
  ScriptPane,
  type ScriptPaneHandle,
} from "../../system/ScriptPane";
import type {
  ScriptSelection,
  WordsSelection,
} from "../../system/scriptPieces";
import type { ScriptPaneReadingPosition } from "../../system/scriptReading";
import { GUEST_EMPTY_COPY } from "./guestLogic";
import { type GuestReading, useGuestReading } from "./useGuestReading";

export type GuestScriptProps = {
  guest?: ScriptGuest;
  layout: "desktop" | "phone";
  script: GuestScriptModel;
  playing: number | readonly number[] | undefined;
  playheadWord?: number;
  /** Words already cut on the host whose replacement transcript has not landed yet. */
  struck?: readonly number[];
  /** Some lines are still being refreshed: the pane says so and follow mode holds still. */
  refreshing?: boolean;
  selectionRefreshing?: boolean;
  onSeek: (seconds: number) => void;
  /** A tap or Enter landed on a word whose time is not known yet. */
  onHeldWord?: () => void;
  onUserScroll?: () => void;
  /** Given with `onSelect` to a guest who may suggest edits; left out, the pane only reads. */
  selection?: ScriptSelection | null;
  onSelect?: (selection: WordsSelection) => void;
  onClearSelection?: () => void;
  reading?: GuestReading;
};

export function GuestScript({
  guest,
  layout,
  script,
  playing,
  playheadWord,
  struck,
  refreshing = false,
  selectionRefreshing = false,
  onSeek,
  onHeldWord,
  onUserScroll,
  selection,
  onSelect,
  onClearSelection,
  reading: providedReading,
}: GuestScriptProps) {
  const { turns, wordStarts, empty } = script;
  const reading = useGuestReading(providedReading);
  const pane = useRef<ScriptPaneHandle>(null);
  const hostEl = useRef<HTMLDivElement>(null);
  const playingList = useMemo(
    () =>
      typeof playing === "number" ? [playing] : playing ? [...playing] : [],
    [playing],
  );
  const first = playingList[0] ?? playheadWord;
  const windowModel = useMemo(() => ({ turns }), [turns]);
  const revealOwed = useCallback(() => true, []);
  const anchorWord = useCallback(() => {
    if (reading.following && !refreshing) return undefined;
    const position = reading.getPosition(script);
    return position?.kind === "word" ? position.index : undefined;
  }, [reading, refreshing, script]);
  const win = useScriptWindow(windowModel, pane, hostEl, {
    playKey: first === undefined ? "" : String(first),
    playing: playingList,
    playheadWord,
    following: reading.following && !refreshing,
    revealOwed,
    anchorWord,
  });
  const windowed = turns.length > WINDOW_LIMIT;
  const { scrollTo, reached } = win;
  const readingPosition = useMemo(
    () => ({
      getPosition: () => {
        const position = reading.getPosition(script);
        if (
          windowed &&
          position &&
          position.kind === "word" &&
          position.turns === script.turns
        ) {
          return { ...position, turns: win.turns };
        }
        return position;
      },
      capture: (position: ScriptPaneReadingPosition) =>
        reading.capture(
          windowed && position.kind === "word" && position.turns === win.turns
            ? { ...position, turns: script.turns }
            : position,
          script,
        ),
      // A follower is restored from where it was looking while lines refresh.
      restore: !reading.following || refreshing,
    }),
    [reading, script, refreshing, windowed, win.turns],
  );
  // A follower has no bookmark outside a hold: the next one starts afresh.
  useEffect(() => {
    if (!refreshing && reading.following) reading.setFollowing(true);
  }, [refreshing, reading]);
  useEffect(() => {
    if (reading.following && !refreshing && first !== undefined)
      scrollTo(first, "nearest");
  }, [reading.following, refreshing, first, scrollTo]);
  const handleCaret = useCallback(
    (before: number) => {
      reached(before);
    },
    [reached],
  );
  const handleSelect = useMemo(
    () =>
      onSelect
        ? (next: WordsSelection) => {
            reached(next.head);
            onSelect(next);
          }
        : undefined,
    [onSelect, reached],
  );
  if (turns.length === 0) {
    return (
      <Cover size="region" glyph="inbox" title="Nothing to read yet">
        {GUEST_EMPTY_COPY[empty]}
      </Cover>
    );
  }
  return (
    <div ref={hostEl} style={{ display: "contents" }}>
      <ScriptPane
        ref={pane}
        turns={win.turns}
        layout={layout}
        guest={guest}
        playing={playing}
        playheadWord={playheadWord}
        struck={struck}
        following={reading.following}
        busy={refreshing}
        selectionRefreshing={selectionRefreshing}
        selection={selection}
        onCaret={handleCaret}
        onSelect={handleSelect}
        onPrimary={
          handleSelect && selection?.kind === "words"
            ? () => {
                const start =
                  wordStarts[Math.min(selection.anchor, selection.head)];
                if (start != null) onSeek(start);
                else onHeldWord?.();
              }
            : undefined
        }
        headerAction={
          onClearSelection ? clearSelectionAction(selection, pane) : undefined
        }
        onClearSelection={onClearSelection}
        onSeek={(index) => {
          const start = wordStarts[index];
          if (start != null) onSeek(start);
          else onHeldWord?.();
        }}
        onUserScroll={() => {
          reading.setFollowing(false);
          onUserScroll?.();
        }}
        onBackToPlayhead={() => {
          reading.setFollowing(true);
          if (first !== undefined) scrollTo(first, "center");
        }}
        onFollowChange={reading.setFollowing}
        readingPosition={readingPosition}
      />
    </div>
  );
}
