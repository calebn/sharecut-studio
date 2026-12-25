import { type KeyboardEvent, useId, useRef } from "react";
import { ToggleButton } from "../ui";
import { BUSY_REASON, unavailableReason } from "../ui/disabledReason";
import { tip } from "../ui/tip";
import { WRITE_REASON } from "./composerBlock";
import { isImeKey } from "./imeKey";
import {
  canSendNote,
  isRestrictedNote,
  type NoteDraft,
  type NoteItem,
  type NoteViewer,
  noteSnippet,
  notesByTake,
  sortNotes,
  visibleNotes,
} from "./notesRailModel";
import { QueueRow } from "./QueueRow";
import { SystemIcon } from "./SystemIcon";
import { useGrowingField } from "./useGrowingField";
import { iconOf } from "./verbDisplay";

export type NotesRailProps = {
  items: NoteItem[];
  /** Who is looking: a guest sees only what `visibleNotes` lets through. */
  viewer: NoteViewer;
  /** The viewer's own participant id, so a guest keeps their own comments. */
  selfId: string;
  draft: string;
  onDraftChange: (draft: string) => void;
  /** The pinned time chip, or null for a session-level comment. */
  draftTime: string | null;
  onClearTime: () => void;
  everyone: boolean;
  /** Only host and producers can widen a comment, so only they get the toggle. */
  onEveryoneChange?: (everyone: boolean) => void;
  onSend: (note: NoteDraft) => void;
  /** The composer still works while paused; the line says the comments land at the pause. */
  paused?: boolean;
  onSelect?: (id: string) => void;
  /** Why comments cannot be posted now. The composer is disabled and the line shows the reason. */
  disabledReason?: string;
  /** Room-wide setting: whether guests see other people's live comments. */
  guestsSeeNotes?: boolean;
  /** When set, shows the "Guests see comments" room setting control (producers). */
  onGuestsSeeNotesChange?: (enabled: boolean) => void;
  guestsSeeNotesBusy?: boolean;
  guestsSeeNotesError?: string | null;
};

/**
 * The Comments rail body: the chronological list of markers and comments as
 * QueueRow comment rows, then one composer. Presentational: the caller owns
 * the draft, the pinned time and the list.
 */
export function NotesRail({
  items,
  viewer,
  selfId,
  draft,
  onDraftChange,
  draftTime,
  onClearTime,
  everyone,
  onEveryoneChange,
  onSend,
  paused = false,
  onSelect,
  disabledReason,
  guestsSeeNotes,
  onGuestsSeeNotesChange,
  guestsSeeNotesBusy = false,
  guestsSeeNotesError,
}: NotesRailProps) {
  const fieldId = useId();
  const input = useRef<HTMLTextAreaElement>(null);
  useGrowingField(input, draft);
  const reasonId = useId();
  const settingHelpId = useId();
  const settingOn = guestsSeeNotes === true;
  const rows = sortNotes(visibleNotes(items, viewer, selfId));
  const blockedReason = unavailableReason(disabledReason);
  const canSend = canSendNote(draft) && blockedReason === undefined;
  const reason = blockedReason ?? WRITE_REASON;
  const send = () => {
    if (!canSend) return;
    onSend({ text: draft.trim(), time: draftTime, everyone });
  };
  // Enter sends. Shift+Enter keeps its newline, and an IME commit is not a send.
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey || isImeKey(event)) return;
    event.preventDefault();
    if (event.repeat) return;
    send();
  };
  const renderRow = (item: NoteItem) => (
    <li key={item.id}>
      <QueueRow
        kind="comment"
        author={item.author}
        snippet={
          item.kind === "marker" ? (
            <>
              <SystemIcon
                name={iconOf("comment")}
                size={14}
                className="sys-notes-pin"
              />
              {noteSnippet(item)}
            </>
          ) : (
            noteSnippet(item)
          )
        }
        fullText={item.kind === "marker" ? undefined : noteSnippet(item)}
        time={item.time ?? undefined}
        timeContext={item.take === undefined ? undefined : `Take ${item.take}`}
        restricted={isRestrictedNote(item)}
        onSelect={onSelect ? () => onSelect(item.id) : undefined}
      />
    </li>
  );
  return (
    <section className="sys-notes" aria-label="Comments">
      {onGuestsSeeNotesChange ? (
        <div className="sys-notes-setting">
          <ToggleButton
            quiet
            className="sys-notes-guests-toggle"
            pressed={settingOn}
            aria-disabled={guestsSeeNotesBusy || undefined}
            aria-describedby={settingHelpId}
            tip={
              guestsSeeNotesBusy
                ? BUSY_REASON
                : "Off: guests see their own comments and everyone’s markers. On: they also see other people’s comments."
            }
            onClick={() => {
              if (!guestsSeeNotesBusy) {
                onGuestsSeeNotesChange(!settingOn);
              }
            }}
          >
            Guests see comments
          </ToggleButton>
          <p id={settingHelpId} className="sys-notes-quiet">
            {guestsSeeNotesBusy
              ? BUSY_REASON
              : settingOn
                ? "On: guests also see other people’s comments."
                : "Off: guests see their own comments and everyone’s markers."}
          </p>
          <div role="status">
            {guestsSeeNotesError ? (
              <p className="inline-error pipeline-error">
                {guestsSeeNotesError}
              </p>
            ) : null}
          </div>
        </div>
      ) : null}
      <div className="sys-notes-history">
        {rows.length === 0 ? (
          <p className="sys-notes-quiet">
            No comments yet. Comments pin to the recording time.
          </p>
        ) : (
          <ul className="sys-notes-list">
            {/* One flat keyed list: the divider is for the eye (each row names
                its take to a screen reader), and rows stay siblings so a focused
                row keeps focus when a new take adds dividers. */}
            {notesByTake(rows).flatMap((run) => [
              ...(run.take === undefined
                ? []
                : [
                    <li
                      key={`take-${run.take}`}
                      className="sys-notes-take"
                      aria-hidden="true"
                    >
                      Take {run.take}
                    </li>,
                  ]),
              ...run.items.map(renderRow),
            ])}
          </ul>
        )}
        {paused ? (
          <p className="sys-notes-quiet">Paused. Comments land at the pause.</p>
        ) : null}
      </div>
      <div className="sys-notes-composer">
        <label className="sr-only" htmlFor={fieldId}>
          Add a comment
        </label>
        <div className="sys-notes-field">
          {draftTime !== null ? (
            <button
              type="button"
              className="sys-notes-time"
              aria-label={`${draftTime}, clear time to make this a session comment`}
              onClick={() => {
                onClearTime();
                // The chip unmounts with the time, so the focus moves to the field.
                input.current?.focus();
              }}
            >
              <span className="sys-mono">{draftTime}</span>
              <SystemIcon name="x" size={12} />
            </button>
          ) : null}
          <textarea
            id={fieldId}
            ref={input}
            className="sys-notes-input"
            rows={1}
            placeholder="Add a comment"
            value={draft}
            disabled={blockedReason !== undefined}
            aria-describedby={canSend ? undefined : reasonId}
            onChange={(event) => onDraftChange(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <button
            type="button"
            className="sys-notes-send"
            aria-label="Post"
            aria-disabled={canSend ? undefined : true}
            onClick={send}
            {...tip(canSend ? "Post" : reason, {
              "aria-describedby": canSend ? undefined : reasonId,
            })}
          >
            <SystemIcon name="arrow-up" size={16} />
          </button>
        </div>
        {!canSend ? (
          <p id={reasonId} className="sys-notes-quiet">
            {reason}
          </p>
        ) : null}
        {onEveryoneChange ? (
          <ToggleButton
            quiet
            className="sys-notes-everyone"
            pressed={everyone}
            tip="On: everyone in the room sees this comment. Off: host and producers only."
            onClick={() => onEveryoneChange(!everyone)}
          >
            Everyone
          </ToggleButton>
        ) : null}
      </div>
    </section>
  );
}
