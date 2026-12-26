import {
  type CSSProperties,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { presenceColorVar } from "../presence/colors";
import { Button, EmptyState } from "../ui";
import { unavailableReason } from "../ui/disabledReason";
import { formatSpan } from "../utils/formatSpan";
import { AbAudition } from "./AbAudition";
import {
  ActionBarInline,
  ActionPrompt,
  type ActionPromptProps,
} from "./ActionBarInline";
import type { AuditionSide } from "./auditionWindow";
import { DotMeter } from "./DotMeter";
import { type DecisionKind, KIND_META } from "./decisionKinds";
import { Skeleton } from "./Skeleton";
import { StatusRow } from "./StatusRow";
import {
  SuggestionWaveform,
  type SuggestionWaveformProps,
} from "./SuggestionWaveform";
import { SystemIcon } from "./SystemIcon";
import { hasCutsSaved, type TimeRange } from "./seconds";
import { TakeSwitcher, type TakeSwitcherProps } from "./TakeSwitcher";
import { useSwipeDecision } from "./useSwipeDecision";
import { iconOf } from "./verbDisplay";
import type { VerbId } from "./verbs";

export type DecisionCardState = "ready" | "loading" | "error" | "empty";

export type DecisionCardProps = {
  kind: DecisionKind;
  title: string;
  /** The surrounding frame already shows the title (a sheet's header), so the card draws none. */
  titleInFrame?: boolean;
  /** "18:36" */
  time: string;
  speaker?: { name: string; colorIndex?: number };
  /** Who proposed it, when a guest did: "Rosa". */
  suggestedBy?: string;
  notes?: readonly string[];
  excerpt?: ReactNode;
  /** With `audition`, which plays the change it frames. */
  waveform?: Omit<SuggestionWaveformProps, "icon" | "readOnly">;
  change?: TimeRange;
  why?: string;
  confidence?: number;
  children?: ReactNode;
  verb?: VerbId;
  verbLabel?: string;
  /** Why the primary cannot be used; it is also off by swipe. */
  verbDisabledReason?: string;
  /** Id of a reason already rendered by the caller, in place of the card's own note. */
  verbReasonNoteId?: string;
  /** Seconds the change saves. Derive it from the waveform range so it follows a dragged handle. */
  savedSeconds?: number;
  audition?: {
    side: AuditionSide;
    onSide: (side: AuditionSide) => void;
    onHear?: (side: AuditionSide, segments: TimeRange[]) => void;
  };
  unsure?: {
    word: string;
    /** The transcript's best guess, "uncle". */
    guess: string;
    disabledReason?: string;
    id?: string;
    /** Source key, or the retained target reference when source evidence is missing. */
    editorIdentity?: string | object;
    resolved?: boolean;
    /** "1 of 3" for the unsure-word pass. */
    step?: { index: number; total: number };
    onFix: (text: string) => void;
    onLooksRight?: () => void;
    onHear?: () => void;
  };
  comment?: {
    author: { name: string; colorIndex?: number };
    time: string;
    body: string;
    replies?: number;
    audioRemoved?: boolean;
  };
  thread?: ReactNode;
  /** A replace pickup with several takes: which one Accept places. */
  takes?: TakeSwitcherProps;
  running?: boolean;
  /** Replaces the primary while a gate holds the verb back. */
  prompt?: ActionPromptProps;
  /** A guest sees the change, hears it and comments, and cannot decide it. */
  readOnly?: boolean;
  /** Editor guests and the owner. Defaults to everyone but a read-only guest. */
  canEdit?: boolean;
  /** False where the Action bar already carries the verbs, as in an Edit Sheet. */
  inlineActions?: boolean;
  /** The word on the Keep side when the kind's own does not fit: "Reject". */
  keepLabel?: string;
  /** Why Keep cannot be used; it is also off by swipe. */
  keepDisabledReason?: string;
  /** `phone` fills the screen, swipes, and moves the Action bar into a dock. `compact` is the 320 px card in an Edit Sheet: no Open in Edit, no swipes, a shorter waveform; a guest gets A/B in the bar beside Comment. */
  layout?: "card" | "phone" | "compact";
  state?: DecisionCardState;
  emptyAction?: { label: string; onClick: () => void };
  onRetry?: () => void;
  onVerb?: () => void;
  onKeep?: () => void;
  onLater?: () => void;
  onOpenInEdit?: () => void;
  onComment?: () => void;
};

function Swatch({ colorIndex }: { colorIndex?: number }) {
  return (
    <span
      className="sys-decision-swatch"
      style={{ "--swatch": presenceColorVar(colorIndex) } as CSSProperties}
      aria-hidden="true"
    />
  );
}

function UnsureWord({
  unsure,
  canSkip,
  noteId,
  onOpenInEdit,
  openInEditDisabledReason,
}: {
  unsure: NonNullable<DecisionCardProps["unsure"]>;
  noteId: string;
  /** The phone dock has no Open in Edit link, so the card carries it. */
  onOpenInEdit?: () => void;
  openInEditDisabledReason?: string;
  /** A cut touching the word can be released with Looks right; the word's own card uses its verb. */
  canSkip: boolean;
}) {
  const fieldId = useId();
  const reason = unavailableReason(unsure.disabledReason);
  const openInEditReason = unavailableReason(openInEditDisabledReason);
  const [fixing, setFixing] = useState(false);
  const [text, setText] = useState(unsure.word);
  const [empty, setEmpty] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const [previousIdentity, setPreviousIdentity] = useState(
    unsure.editorIdentity,
  );
  if (previousIdentity !== unsure.editorIdentity) {
    setPreviousIdentity(unsure.editorIdentity);
    setFixing(false);
    setText(unsure.word);
    setEmpty(false);
  }
  return (
    <div className="sys-decision-unsure">
      <p className="sys-decision-unsure-line">
        {unsure.step ? (
          <span className="sys-mono">
            {unsure.step.index} of {unsure.step.total}
          </span>
        ) : null}
        <span>
          Unsure word: is this{" "}
          <span className="sys-sugg-unsure">“{unsure.guess}”</span>?
        </span>
      </p>
      <div className="sys-decision-unsure-row">
        <Button
          variant="link"
          disabledReason={reason}
          aria-expanded={fixing}
          aria-controls={fieldId}
          onClick={() => setFixing(!fixing)}
        >
          <SystemIcon name={iconOf("fixText")} size={16} />
          Fix text
        </Button>
        {unsure.onHear ? (
          <Button
            variant="link"
            onClick={unsure.onHear}
            disabledReason={reason}
          >
            <SystemIcon name="play" size={16} />
            Hear
          </Button>
        ) : null}
        {onOpenInEdit ? (
          <Button
            variant="link"
            onClick={onOpenInEdit}
            disabledReason={openInEditReason}
            aria-describedby={
              openInEditReason !== undefined ? noteId : undefined
            }
          >
            <SystemIcon name="stage-edit" size={16} />
            Open in Edit
          </Button>
        ) : null}
        {canSkip ? (
          <Button
            variant="link"
            onClick={unsure.onLooksRight}
            disabledReason={reason}
          >
            <SystemIcon name={iconOf("approve")} size={16} />
            Looks right
          </Button>
        ) : null}
      </div>
      {reason !== undefined ? <p id={noteId}>{reason}</p> : null}
      {fixing ? (
        <form
          id={fieldId}
          className="sys-decision-fix"
          onSubmit={(event) => {
            event.preventDefault();
            if (reason !== undefined) return;
            if (!text.trim()) {
              setEmpty(true);
              field.current?.focus();
              return;
            }
            unsure.onFix(text.trim());
            setFixing(false);
          }}
        >
          <input
            ref={field}
            aria-label={`Corrected text for “${unsure.word}”`}
            aria-invalid={empty}
            value={text}
            onChange={(event) => {
              setText(event.target.value);
              setEmpty(false);
            }}
          />
          <Button type="submit" disabledReason={reason}>
            Save
          </Button>
          {empty ? <p role="alert">Type the corrected word.</p> : null}
        </form>
      ) : null}
    </div>
  );
}

/** The keys, said once per session in the card's footer and then only on hover; X leaves a Leave card's audio as it is. */
const keysLine = (leave: boolean) =>
  `Enter decides · X ${leave ? "leaves it" : "keeps"} · ↓ for later · A and B hear it · Space plays · E opens it in Edit · C comments · Shift+Enter does the whole group`;

let keysIntroSeen = false;

/** One decidable item. On phone it fills the screen and swipes decide it. */
export function DecisionCard(props: DecisionCardProps) {
  const {
    kind,
    title,
    titleInFrame,
    time,
    speaker,
    suggestedBy,
    notes,
    excerpt,
    waveform,
    why,
    confidence,
    children,
    verb,
    verbLabel,
    verbDisabledReason,
    verbReasonNoteId,
    savedSeconds,
    audition,
    unsure,
    comment,
    thread,
    takes,
    running = false,
    prompt,
    readOnly = false,
    canEdit,
    inlineActions = true,
    keepLabel,
    keepDisabledReason,
    layout = "card",
    state = "ready",
    emptyAction,
    onRetry,
    onVerb,
    onKeep,
    onLater,
    onOpenInEdit,
    onComment,
  } = props;
  const headingId = useId();
  const localVerbNoteId = useId();
  const verbNoteId = verbReasonNoteId ?? localVerbNoteId;
  const unsureNoteId = useId();
  const meta = KIND_META[kind];
  const phone = layout === "phone";
  const shownVerbLabel =
    verbLabel ?? (verb && verb !== meta.verb ? undefined : meta.verbLabel);
  const compact = layout === "compact";
  const verbDisabled = unavailableReason(verbDisabledReason);
  const keepDisabled = unavailableReason(keepDisabledReason);
  const holdVerb =
    unsure !== undefined && kind !== "unsure-word" && !unsure.resolved;
  const verbReason = holdVerb ? "Check the unsure word first." : verbDisabled;
  const verbHeld = running || holdVerb || verbDisabled !== undefined;
  const openInEditDisabledReason =
    !readOnly && kind === "unsure-word"
      ? unavailableReason(unsure?.disabledReason)
      : undefined;
  const [keysIntro] = useState(() => !keysIntroSeen);
  useEffect(() => {
    keysIntroSeen = true;
  }, []);
  const swipes = phone && !readOnly && state === "ready";
  const swipe = useSwipeDecision(
    {
      verb: verbHeld ? undefined : onVerb,
      keep: keepDisabled === undefined ? onKeep : undefined,
      next: onLater,
    },
    { disabled: !swipes, dragScrolls: true },
  );

  if (state !== "ready") {
    return (
      <section
        className="sys-decision"
        data-layout={layout}
        data-state={state}
        aria-label="Decision"
      >
        {state === "loading" ? <Skeleton layout="cards" rows={3} /> : null}
        {state === "error" ? (
          <StatusRow
            state="failed"
            title="Could not load this one"
            detail="Your other decisions are saved."
            action={
              onRetry ? { label: "Try again", onAction: onRetry } : undefined
            }
          />
        ) : null}
        {state === "empty" ? (
          <div className="sys-decision-empty">
            <SystemIcon name="inbox" size={48} />
            <EmptyState as="div" action={emptyAction}>
              {readOnly ? "No comments yet" : "Nothing to decide"}
            </EmptyState>
          </div>
        ) : null}
      </section>
    );
  }

  const change: TimeRange | null = waveform
    ? { start: waveform.start, end: waveform.end }
    : (props.change ?? null);
  const drag = swipe.drag?.intent === "verb" && verbHeld ? null : swipe.drag;
  const revealIcon =
    drag?.intent === "verb"
      ? iconOf(verb ?? meta.verb)
      : drag?.intent === "keep"
        ? iconOf("keep")
        : iconOf("later");

  const ab =
    audition && change ? (
      <AbAudition
        side={audition.side}
        change={change}
        onSelect={(side, segments) => {
          audition.onSide(side);
          audition.onHear?.(side, segments);
        }}
      />
    ) : null;
  const abInBar = phone || readOnly;

  return (
    <article
      className="sys-decision"
      data-kind={kind}
      data-layout={layout}
      data-state="ready"
      {...(titleInFrame
        ? { "aria-label": title }
        : { "aria-labelledby": headingId })}
      style={
        drag
          ? ({
              "--swipe-x": `${drag.dx}px`,
              "--swipe-y": `${Math.min(0, drag.dy)}px`,
            } as CSSProperties)
          : undefined
      }
      data-swipe={drag?.committed ? drag.intent : undefined}
    >
      {phone && drag?.intent ? (
        <div
          className="sys-decision-reveal"
          data-intent={drag.intent}
          aria-hidden="true"
        >
          <span
            style={{ "--grow": 0.6 + 0.4 * drag.progress } as CSSProperties}
          >
            <SystemIcon name={revealIcon} size={32} />
          </span>
        </div>
      ) : null}
      <div
        className="sys-decision-body"
        data-swipes={swipes || undefined}
        {...swipe.bind}
      >
        <p className="sys-decision-kind">
          <SystemIcon name={meta.icon} size={16} />
          <span>{meta.label}</span>
          {kind === "comment" && thread ? null : (
            <span className="sys-mono">{time}</span>
          )}
          {speaker ? (
            <span className="sys-decision-speaker">
              <Swatch colorIndex={speaker.colorIndex} />
              {speaker.name}
            </span>
          ) : null}
          {suggestedBy ? (
            <span className="sys-decision-guest">
              Suggested by {suggestedBy}
            </span>
          ) : null}
        </p>
        {titleInFrame ? null : (
          <h2 id={headingId} className="sys-decision-title">
            {title}
          </h2>
        )}
        {excerpt ? <p className="sys-decision-excerpt">{excerpt}</p> : null}
        {kind === "comment" && thread ? (
          <div>{thread}</div>
        ) : comment && kind === "comment" ? (
          <blockquote className="sys-decision-comment">
            <p className="sys-decision-comment-by">
              <Swatch colorIndex={comment.author.colorIndex} />
              {comment.author.name}
              {comment.audioRemoved ? (
                <span className="sys-comment-audio-removed sys-tone-warning">
                  Audio removed
                </span>
              ) : null}
            </p>
            <p>{comment.body}</p>
            {comment.replies ? (
              <p className="sys-decision-comment-replies">
                {comment.replies === 1
                  ? "1 reply"
                  : `${comment.replies} replies`}
              </p>
            ) : null}
          </blockquote>
        ) : null}
        {waveform && KIND_META[kind].wave ? (
          <>
            <SuggestionWaveform
              {...waveform}
              icon={meta.icon}
              readOnly={readOnly}
              onAdjustStart={() => {
                waveform.onAdjustStart?.();
                if (audition && audition.side !== "B") audition.onSide("B");
              }}
            />
            {savedSeconds === undefined ||
            !hasCutsSaved(savedSeconds) ? null : (
              <p className="sys-decision-saves sys-mono" aria-live="polite">
                Saves {formatSpan(savedSeconds)}
              </p>
            )}
          </>
        ) : null}
        {why ? <p className="sys-decision-why">{why}</p> : null}
        {notes?.map((note) => (
          <p key={note} className="sys-decision-why">
            {note}
          </p>
        ))}
        {confidence === undefined ? null : (
          <DotMeter label="Confidence" value={confidence} />
        )}
        {children}
        {takes && !readOnly ? <TakeSwitcher {...takes} /> : null}
        {verbReason && !readOnly && !verbReasonNoteId ? (
          <p id={verbNoteId} className="sys-decision-why">
            {verbReason}
          </p>
        ) : null}
        {unsure && !readOnly ? (
          <UnsureWord
            key={
              typeof unsure.editorIdentity === "string"
                ? unsure.editorIdentity
                : unsure.id
            }
            unsure={unsure}
            canSkip={kind !== "unsure-word" && !unsure.resolved}
            noteId={unsureNoteId}
            onOpenInEdit={phone && canEdit !== false ? onOpenInEdit : undefined}
            openInEditDisabledReason={openInEditDisabledReason}
          />
        ) : null}
        {phone &&
        !readOnly &&
        !unsure &&
        kind !== "comment" &&
        kind !== "check" &&
        kind !== "unsure-word" &&
        kind !== "pickup" &&
        canEdit !== false &&
        onOpenInEdit &&
        verbDisabled !== undefined ? (
          <div className="sys-decision-unsure-row">
            <Button variant="link" onClick={onOpenInEdit}>
              <SystemIcon name="stage-edit" size={16} />
              Open in Edit
            </Button>
          </div>
        ) : null}
        {abInBar ? null : ab}
      </div>
      {prompt && !readOnly ? <ActionPrompt {...prompt} /> : null}
      {inlineActions ? (
        <ActionBarInline
          form={phone ? "dock" : "inline"}
          verb={verb ?? meta.verb}
          verbLabel={shownVerbLabel}
          verbNoteId={verbNoteId}
          verbDisabledReason={verbReason}
          readOnly={readOnly}
          canEdit={canEdit}
          showOpenInEdit={!compact}
          promptOpen={running || prompt !== undefined}
          keepLabel={keepLabel ?? meta.keepLabel}
          keepDisabledReason={keepDisabled}
          center={abInBar ? ab : undefined}
          onKeep={onKeep}
          onVerb={onVerb}
          onLater={onLater}
          onOpenInEdit={onOpenInEdit}
          openInEditDisabledReason={openInEditDisabledReason}
          openInEditNoteId={
            openInEditDisabledReason !== undefined ? unsureNoteId : undefined
          }
          onComment={onComment}
        />
      ) : null}
      {layout === "card" && !readOnly ? (
        <p
          className="sys-decision-keys"
          data-intro={keysIntro ? "true" : undefined}
        >
          {keysLine(shownVerbLabel === "Leave")}
        </p>
      ) : null}
      {comment && kind !== "comment" ? (
        <p className="sys-decision-thread">
          <SystemIcon name={iconOf("comment")} size={14} />
          <span className="sys-decision-thread-by">{comment.author.name}</span>
          <span className="sys-decision-thread-body">{comment.body}</span>
        </p>
      ) : null}
    </article>
  );
}
