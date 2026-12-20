import {
  memo,
  useCallback,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { APPLY_RUNNING_REASON } from "../../commands/wordListApply";
import { SystemIcon } from "../../system/SystemIcon";
import { Button } from "../../ui";
import type { WordListState, WordRow } from "./useWordList";

const SHOW_ALL_FROM = 7;
const COLLAPSED_ROWS = 5;
const REMOVE_REPEAT_MS = 500;

export type LearnedWordsProps = {
  state: WordListState;
  onRemove: (row: WordRow) => void;
  onRetry: () => void;
  onApply: () => void;
  applying: boolean;
  pipelineBusy: boolean;
};

type RowProps = {
  row: WordRow;
  onRemove: (row: WordRow, at: number) => void;
  at: number;
};

const WordRowItem = memo(function WordRowItem({ row, onRemove, at }: RowProps) {
  return (
    <li
      className="sys-wordlist-row"
      data-word-id={row.id}
      data-active={row.active ? "true" : "false"}
    >
      <span className="sys-wordlist-text">
        <span className="sys-wordlist-heard">{row.match}</span>
        <span className="sys-wordlist-arrow" aria-hidden="true">
          {" → "}
        </span>
        <span className="sr-only"> becomes </span>
        <span className="sys-wordlist-corrected">{row.replace}</span>
        {row.active ? null : (
          <span className="sys-wordlist-status">
            Not used. Another spelling for these words takes priority.
          </span>
        )}
      </span>
      <Button
        className="ui-control--quiet sys-wordlist-remove"
        aria-label={`Remove “${row.match} → ${row.replace}” from the word list`}
        title="Remove from word list"
        onClick={() => onRemove(row, at)}
      >
        <SystemIcon name="x" size={12} />
      </Button>
    </li>
  );
});

export function LearnedWords({
  state,
  onRemove,
  onRetry,
  onApply,
  applying,
  pipelineBusy,
}: LearnedWordsProps) {
  const titleId = useId();
  const introId = useId();
  const listId = useId();
  const reasonId = useId();
  const [expanded, setExpanded] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const pending = useRef<{ id: string; at: number } | null>(null);
  const lastRemoveAt = useRef(0);
  const { rows, status, limit } = state;
  const collapsible = rows.length >= SHOW_ALL_FROM;
  const canApply = status === "ready" && rows.some((row) => row.active);
  const shown = collapsible && !expanded ? rows.slice(0, COLLAPSED_ROWS) : rows;

  useLayoutEffect(() => {
    const gone = pending.current;
    if (!gone || rows.some((row) => row.id === gone.id)) return;
    pending.current = null;
    const buttons = [
      ...(root.current?.querySelectorAll<HTMLElement>(".sys-wordlist-remove") ??
        []),
    ];
    const target =
      buttons[Math.min(gone.at, buttons.length - 1)] ??
      root.current?.querySelector<HTMLElement>(".sys-wordlist-more") ??
      root.current?.querySelector<HTMLElement>("h3");
    target?.focus();
  }, [rows]);

  const remove = useCallback(
    (row: WordRow, at: number) => {
      const now = Date.now();
      if (now - lastRemoveAt.current < REMOVE_REPEAT_MS) return;
      lastRemoveAt.current = now;
      pending.current = { id: row.id, at };
      onRemove(row);
    },
    [onRemove],
  );

  return (
    <div
      ref={root}
      className="sys-wordlist"
      role="group"
      aria-labelledby={titleId}
      aria-describedby={introId}
      data-word-list=""
    >
      <h3 id={titleId} className="sys-prepare-subtitle" tabIndex={-1}>
        Word list
      </h3>
      <p id={introId} className="sys-prepare-note">
        Applied the next time the transcript is cleaned up, or now with Apply to
        transcript. Removing a word does not change the transcript.
      </p>
      {canApply ? (
        <>
          <Button
            className="ui-control--quiet sys-wordlist-apply"
            aria-disabled={pipelineBusy ? "true" : undefined}
            aria-busy={applying ? "true" : undefined}
            aria-describedby={pipelineBusy ? reasonId : undefined}
            onClick={() => {
              if (pipelineBusy || applying) return;
              onApply();
            }}
          >
            {applying ? "Applying…" : "Apply to transcript"}
          </Button>
          {pipelineBusy ? (
            <p id={reasonId} className="sys-prepare-note">
              {APPLY_RUNNING_REASON}
            </p>
          ) : null}
        </>
      ) : null}
      {status === "failed" ? (
        <>
          <p className="sys-prepare-note">Couldn't load the word list.</p>
          <Button
            className="ui-control--quiet sys-wordlist-more"
            aria-label="Try again to load the word list"
            onClick={onRetry}
          >
            Try again
          </Button>
        </>
      ) : null}
      {status === "ready" && rows.length === 0 ? (
        <p className="sys-prepare-note">
          No words yet. When you fix a misheard word in Edit or Review, choose
          Add to word list to keep its spelling for this episode.
        </p>
      ) : null}
      {status === "ready" && rows.length >= limit ? (
        <p className="sys-prepare-note">
          The word list is full ({limit} words). Remove one to add another.
        </p>
      ) : null}
      {status === "ready" && rows.length > 0 ? (
        <ul id={listId} className="sys-wordlist-list" role="list">
          {shown.map((row, at) => (
            <WordRowItem key={row.id} row={row} at={at} onRemove={remove} />
          ))}
        </ul>
      ) : null}
      {status === "ready" && collapsible ? (
        <Button
          className="ui-control--quiet sys-wordlist-more"
          aria-expanded={expanded}
          aria-controls={listId}
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? "Show fewer words" : `Show all ${rows.length} words`}
        </Button>
      ) : null}
    </div>
  );
}
