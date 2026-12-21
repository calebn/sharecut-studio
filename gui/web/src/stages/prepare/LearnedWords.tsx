import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { APPLY_RUNNING_REASON } from "../../commands/wordListApply";
import { SystemIcon } from "../../system/SystemIcon";
import { Button, Field } from "../../ui";
import type { WordListState, WordRow } from "./useWordList";
import {
  filterWordRows,
  foldText,
  keyWordRows,
  orderWordRows,
  type WordSort,
} from "./wordListView";

const SHOW_ALL_FROM = 7;
const COLLAPSED_ROWS = 5;
const REMOVE_REPEAT_MS = 500;
const COUNT_SETTLE_MS = 500;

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
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<WordSort>("newest");
  const [countText, setCountText] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const pending = useRef<{ id: string; at: number } | null>(null);
  const lastRemoveAt = useRef(0);
  const { rows, status, limit } = state;
  const [kept, setKept] = useState(false);
  const long = status === "ready" && rows.length >= SHOW_ALL_FROM;
  if (long && !kept) setKept(true);
  if (
    status === "ready" &&
    rows.length === 0 &&
    (kept || query !== "" || sort !== "newest")
  ) {
    setKept(false);
    setQuery("");
    setSort("newest");
  }
  const tools = status === "ready" && rows.length > 0 && (long || kept);
  const effQuery = tools ? query : "";
  const effSort = tools ? sort : "newest";
  const folded = foldText(effQuery);
  const searching = folded !== "";
  const keyed = useMemo(() => keyWordRows(rows), [rows]);
  const view = useMemo(
    () =>
      orderWordRows(
        filterWordRows(keyed, effQuery).map(({ row }) => row),
        effSort,
      ),
    [keyed, effQuery, effSort],
  );
  const collapsible = !searching && rows.length >= SHOW_ALL_FROM;
  const canApply = status === "ready" && rows.some((row) => row.active);
  const shown = collapsible && !expanded ? view.slice(0, COLLAPSED_ROWS) : view;
  const matches = view.length;
  const total = rows.length;
  const shownQuery = effQuery.trim();

  useEffect(() => {
    if (!searching) {
      setCountText("");
      return;
    }
    setCountText("");
    const timer = setTimeout(
      () =>
        setCountText(
          matches === 0
            ? `No words match “${shownQuery}”.`
            : `${matches} of ${total} words`,
        ),
      COUNT_SETTLE_MS,
    );
    return () => clearTimeout(timer);
  }, [searching, matches, total, shownQuery]);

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
      root.current?.querySelector<HTMLElement>('input[type="search"]') ??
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
      {tools ? (
        <>
          <div className="sys-wordlist-tools">
            <Field label="Search the word list" className="sys-wordlist-search">
              {(control) => (
                <input
                  {...control}
                  ref={search}
                  type="search"
                  autoComplete="off"
                  spellCheck={false}
                  enterKeyHint="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              )}
            </Field>
            <Field label="Sort" className="sys-wordlist-sort">
              {(control) => (
                <select
                  {...control}
                  value={sort}
                  onChange={(event) => setSort(event.target.value as WordSort)}
                >
                  <option value="newest">Newest first</option>
                  <option value="az">A to Z</option>
                </select>
              )}
            </Field>
          </div>
          <div className="sys-wordlist-feedback">
            <p className="sys-prepare-note sys-wordlist-count" role="status">
              {searching ? countText : ""}
            </p>
            {effQuery !== "" ? (
              <Button
                className="ui-control--quiet sys-wordlist-clear"
                onClick={() => {
                  setQuery("");
                  search.current?.focus();
                }}
              >
                Clear search
              </Button>
            ) : null}
          </div>
        </>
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
          {expanded ? "Show fewer words" : `Show all ${total} words`}
        </Button>
      ) : null}
    </div>
  );
}
