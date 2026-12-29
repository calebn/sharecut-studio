import {
  type CSSProperties,
  Fragment,
  memo,
  type ReactNode,
  useContext,
  useMemo,
} from "react";
import { SPACE_PLAYS } from "../keymap/typing";
import { presenceAnchorProps } from "../presence/anchors";
import { presenceColorVar } from "../presence/colors";
import {
  TRANSCRIPT_AUDIBILITY_LOCKED_TIP,
  TRANSCRIPT_SUSPECT_HALLUCINATION_TIP,
} from "../transcript/transcriptModeCopy";
import { tip } from "../ui/tip";
import { spaceBetween } from "../utils/wordSpacing";
import { SpeakerLabel } from "./ScriptSpeakerLabel";
import { Seam, type SeamRoll } from "./Seam";
import { Suggestion } from "./Suggestion";
import { SystemIcon } from "./SystemIcon";
import {
  type FoundHit,
  type ScriptActions,
  SeamRollContext,
} from "./scriptLive";
import {
  overlaps,
  pieceEnd,
  pieceStart,
  type ScriptCaret,
  type ScriptPiece,
  type ScriptSpan,
  type ScriptTurn,
  type ScriptWord,
  settlingBars,
  spaceBetweenPieces,
  turnAttributes,
  type WordFound,
  within,
  wordFlagAttributes,
  wordLabel,
} from "./scriptPieces";

type TurnProps = {
  turn: ScriptTurn;
  pieces: ScriptPiece[];
  continued: boolean;
  playing: readonly number[];
  struck: readonly number[];
  selection: ScriptSpan | null;
  selectedCut: string | undefined;
  selectedSuggestion: string | undefined;
  carets: readonly ScriptCaret[];
  found: readonly FoundHit[];
  tabStop: number;
  renderEditor: ((span: ScriptSpan) => ReactNode) | undefined;
  editSlot: ScriptSpan | null;
  canSeekTurn: boolean;
  canSpeaker: boolean;
  actions: ScriptActions;
};

export const TurnView = memo(function TurnView({
  turn,
  pieces,
  continued,
  playing,
  struck,
  selection,
  selectedCut,
  selectedSuggestion,
  carets,
  found,
  tabStop,
  renderEditor,
  editSlot,
  canSeekTurn,
  canSpeaker,
  actions,
}: TurnProps) {
  const foundWords = useMemo(() => {
    const byWord = new Map<number, WordFound>();
    for (const hit of found) {
      for (const index of hit.indices) {
        if (!byWord.has(index))
          byWord.set(index, hit.current ? "current" : "match");
      }
    }
    return byWord;
  }, [found]);
  const foundAt = (index: number) => foundWords.get(index);
  // Piece keys are relative to the turn, so a turn that only moved keeps its nodes.
  const turnBase = turn.words[0]?.index ?? 0;
  const word = (w: ScriptWord) => (
    <WordView
      word={w}
      selected={within(selection, w.index)}
      playing={playing.includes(w.index)}
      struck={struck.includes(w.index)}
      tabbable={w.index === tabStop}
      found={foundAt(w.index)}
      actions={actions}
    />
  );
  const gapSelected = (from: number, to: number) =>
    selection !== null && from >= selection.start && to <= selection.end;

  function renderPiece(piece: ScriptPiece): ReactNode {
    switch (piece.kind) {
      case "word":
        return word(piece.word);
      case "cut":
        return (
          <SeamView
            piece={piece}
            selected={selectedCut === piece.id}
            inSelection={
              selectedCut !== piece.id &&
              overlaps(selection, piece.start, piece.end)
            }
            tabbable={piece.start === tabStop}
            actions={actions}
          />
        );
      case "suggestion":
        return (
          <RunView
            piece={piece}
            selected={
              selectedSuggestion === piece.id ||
              overlaps(selection, piece.start, piece.end)
            }
            playing={playing.some((i) => i >= piece.start && i <= piece.end)}
            tabbable={piece.start === tabStop}
            actions={actions}
          />
        );
      case "muted":
        return (
          <span className="sys-script-muted">
            <SystemIcon name="volume-x" size={14} />
            {piece.words.map((w, at) => (
              <Fragment key={w.index - turnBase}>
                {at > 0 ? (
                  <Gap
                    space={spaceBetween(
                      piece.words[at - 1]?.text ?? "",
                      w.text,
                    )}
                    selected={gapSelected(
                      piece.words[at - 1]?.index ?? w.index,
                      w.index,
                    )}
                  />
                ) : null}
                {carets.length > 0 ? (
                  <Carets carets={carets} from={w.index} to={w.index} />
                ) : null}
                {word(w)}
              </Fragment>
            ))}
          </span>
        );
      case "editing":
        return renderEditor && editSlot ? (
          <span className="sys-script-editor">{renderEditor(editSlot)}</span>
        ) : null;
    }
  }

  return (
    <div
      role="group"
      className="sys-script-turn"
      data-turn-id={turn.id}
      {...turnAttributes(turn)}
    >
      <div
        className="sys-script-margin"
        style={
          {
            "--sys-person-color": presenceColorVar(turn.speaker.colorIndex),
          } as CSSProperties
        }
      >
        {continued ? null : (
          <>
            <SpeakerLabel
              turn={turn}
              interactive={canSpeaker}
              actions={actions}
            />
            {canSeekTurn ? (
              <button
                type="button"
                className="sys-script-time"
                tabIndex={-1}
                data-margin="time"
                {...SPACE_PLAYS}
                aria-label={`Go to ${turn.time}`}
                ref={(el) => actions.registerMargin(turn.id, "time", el)}
                onKeyDown={(event) => actions.marginKey(event, turn.id, "time")}
                onClick={() => actions.seekTurn(turn.id)}
              >
                {turn.time}
              </button>
            ) : (
              <span className="sys-script-time">{turn.time}</span>
            )}
          </>
        )}
      </div>
      <p className="sys-script-text" dir="auto">
        {turn.settling ? (
          <>
            <span aria-hidden="true">
              {settlingBars(turn.settling).map(({ key, chars }, at) => (
                <Fragment key={key}>
                  {at > 0 ? " " : null}
                  <span
                    className="sys-script-settling-bar"
                    style={{ "--sys-settling-chars": chars } as CSSProperties}
                  />
                </Fragment>
              ))}
            </span>
            <span className="sr-only">Updating this line</span>
          </>
        ) : null}
        {pieces.map((piece, at) => {
          const start = pieceStart(piece);
          const previous = pieces[at - 1];
          return (
            <Fragment key={start - turnBase}>
              {previous ? (
                <Gap
                  space={spaceBetweenPieces(previous, piece)}
                  selected={gapSelected(pieceEnd(previous), start)}
                />
              ) : null}
              {piece.kind === "muted" || carets.length === 0 ? null : (
                <Carets carets={carets} from={start} to={pieceEnd(piece)} />
              )}
              {renderPiece(piece)}
            </Fragment>
          );
        })}
      </p>
    </div>
  );
});

type WordProps = {
  word: ScriptWord;
  selected: boolean;
  playing: boolean;
  struck: boolean;
  tabbable: boolean;
  found: WordFound | undefined;
  actions: ScriptActions;
};

const WordView = memo(function WordView({
  word,
  selected,
  playing,
  struck,
  tabbable,
  found,
  actions,
}: WordProps) {
  const index = word.index;
  return (
    <button
      type="button"
      ref={(el) => actions.register(index, el)}
      className="sys-script-word"
      {...SPACE_PLAYS}
      data-stop={index}
      data-word-key={word.key}
      {...(word.anchor ? presenceAnchorProps(word.anchor) : {})}
      data-state={
        struck
          ? "cut"
          : word.mark?.kind === "suggested"
            ? undefined
            : word.mark?.kind
      }
      data-playing={playing ? "" : undefined}
      data-selected={selected ? "" : undefined}
      {...wordFlagAttributes(word)}
      data-found={found}
      tabIndex={tabbable ? 0 : -1}
      aria-label={wordLabel(word, { selected, found, struck })}
      aria-current={playing ? "true" : undefined}
      onClick={(event) => actions.click(index, event)}
      onKeyDown={(event) => actions.key(event, index)}
      {...tip(
        [
          word.locked && TRANSCRIPT_AUDIBILITY_LOCKED_TIP,
          word.hallucination && TRANSCRIPT_SUSPECT_HALLUCINATION_TIP,
        ]
          .filter(Boolean)
          .join("\n") || undefined,
      )}
    >
      {word.text}
      {word.locked ? (
        <SystemIcon name="lock" size={8} className="sys-script-lock" />
      ) : null}
    </button>
  );
});

const SeamView = memo(function SeamView({
  piece,
  selected,
  inSelection,
  tabbable,
  actions,
}: {
  piece: Extract<ScriptPiece, { kind: "cut" }>;
  selected: boolean;
  /** A run of words is selected across the pill: tinted, but not itself pressed. */
  inSelection: boolean;
  tabbable: boolean;
  actions: ScriptActions;
}) {
  const { start, id } = piece;
  const rolls = useContext(SeamRollContext);
  const roll: SeamRoll | undefined =
    !piece.continued && rolls?.canRoll(id)
      ? {
          limits: () => rolls.limits(id),
          onCommit: (ms) => rolls.commit(id, ms),
        }
      : undefined;
  return (
    <span
      className="sys-script-pill"
      data-stop={start}
      data-seam-id={id}
      data-in-selection={inSelection ? "" : undefined}
      ref={(el) => actions.register(start, el)}
    >
      <Seam
        roll={roll}
        form="pill"
        removed={piece.removed}
        words={piece.words}
        continued={piece.continued}
        continues={piece.continues}
        selected={selected}
        tabIndex={tabbable ? 0 : -1}
        onKeyDown={(event) => actions.key(event, start)}
        onSelect={() => actions.seam(id)}
      />
    </span>
  );
});

const RunView = memo(function RunView({
  piece,
  selected,
  playing,
  tabbable,
  actions,
}: {
  piece: Extract<ScriptPiece, { kind: "suggestion" }>;
  selected: boolean;
  playing: boolean;
  tabbable: boolean;
  actions: ScriptActions;
}) {
  const { start, id } = piece;
  return (
    <button
      type="button"
      ref={(el) => actions.register(start, el)}
      className="sys-script-run"
      {...SPACE_PLAYS}
      data-stop={start}
      data-selected={selected ? "" : undefined}
      data-playing={playing ? "" : undefined}
      tabIndex={tabbable ? 0 : -1}
      aria-label={`Suggested cut: ${piece.text}`}
      aria-pressed={selected}
      aria-current={playing ? "true" : undefined}
      onKeyDown={(event) => actions.key(event, start)}
      onClick={() => actions.suggestion(id)}
    >
      <Suggestion segments={[{ text: piece.text, struck: true }]} />
    </button>
  );
});

/** Between two words: a space, or only a place where the line can wrap (Chinese, Thai). */
const Gap = memo(function Gap({
  space,
  selected,
}: {
  space: "" | " ";
  selected: boolean;
}) {
  if (space === "") return <wbr />;
  return (
    <span className="sys-script-gap" data-selected={selected ? "" : undefined}>
      {space}
    </span>
  );
});

const Carets = memo(function Carets({
  carets,
  from,
  to,
}: {
  carets: readonly ScriptCaret[];
  from: number;
  to: number;
}) {
  return carets
    .filter((caret) => caret.before >= from && caret.before <= to)
    .map((caret, at) => (
      <span
        key={`${caret.person?.name ?? "own"}-${at}`}
        className="sys-script-caret"
        data-own={caret.person ? undefined : ""}
        style={
          caret.person
            ? ({
                "--sys-person-color": presenceColorVar(caret.person.colorIndex),
              } as CSSProperties)
            : undefined
        }
        aria-hidden={caret.person ? undefined : "true"}
      >
        {caret.person ? (
          <span className="sr-only">{caret.person.name}'s cursor</span>
        ) : null}
      </span>
    ));
});
