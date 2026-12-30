import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { listGlossaryEntries } from "../../api";
import { execute } from "../../commands/execute";
import { useWordListApplying } from "../../commands/wordListApplying";
import { useLatestRequest } from "../../hooks/useLatestRequest";
import { useDawStore } from "../../state/dawStore";
import { onWordListChanged } from "../../transcript/wordListChanged";
import { removeWordFromList } from "../../transcript/wordListOffer";
import type {
  GlossaryEntryResponse,
  GlossaryListEntryResponse,
} from "../../types/api.generated";

export type WordRow = GlossaryListEntryResponse;

export type WordListState = {
  status: "loading" | "ready" | "failed";
  rows: readonly WordRow[];
  limit: number;
};

export const WORD_LIST_REFETCH_MS = 5000;
const DEFAULT_LIMIT = 200;

let shownIds: ReadonlySet<string> = new Set();

type Scoped = WordListState & { key: string };

export function sortWordRows(entries: readonly WordRow[]): WordRow[] {
  return entries
    .map((row, at) => ({ row, at }))
    .sort((a, b) =>
      a.row.added_at === b.row.added_at
        ? b.at - a.at
        : a.row.added_at < b.row.added_at
          ? 1
          : -1,
    )
    .map(({ row }) => row);
}

function restoredFocus(id: string, back: boolean): HTMLElement | null {
  if (!back) return null;
  const row = [
    ...document.querySelectorAll<HTMLElement>(
      "[data-word-list] [data-word-id]",
    ),
  ].find((one) => one.dataset.wordId === id);
  return (
    row?.querySelector<HTMLElement>(".sys-wordlist-remove") ??
    document.querySelector<HTMLElement>(
      '[data-word-list] input[type="search"]',
    ) ??
    document.querySelector<HTMLElement>("[data-word-list] h3")
  );
}

export function useWordList(
  projectPath: string,
  projectEpoch: number,
  enabled: boolean,
) {
  const key = `${projectPath}\u0000${projectEpoch}`;
  const [held, setHeld] = useState<Scoped>({
    key,
    status: "loading",
    rows: [],
    limit: DEFAULT_LIMIT,
  });
  const latest = useLatestRequest();
  const removing = useRef(new Set<string>());
  const request = useRef<() => void>(() => undefined);
  const applying = useWordListApplying();
  // Undo, Redo and Go back change the list without telling this hook.
  const head = useDawStore((s) => s.project?.history.head_id);
  const seenHead = useRef(head);
  const wasApplying = useRef(false);
  const scope = useRef({ projectPath, projectEpoch });

  useLayoutEffect(() => {
    shownIds = new Set(held.rows.map((one) => one.id));
  });

  useEffect(() => {
    scope.current = { projectPath, projectEpoch };
  }, [projectPath, projectEpoch]);

  useEffect(() => {
    if (!enabled) return;
    const token = latest.begin();
    const gone = removing.current;
    gone.clear();
    let controller: AbortController | null = null;
    let trailing = false;
    let loaded = false;
    let startedAt = Number.NEGATIVE_INFINITY;
    let seq = 0;
    const mutations = new Map<
      string,
      { seq: number; entry?: GlossaryEntryResponse }
    >();

    const fetchOnce = () => {
      const mine = new AbortController();
      controller = mine;
      startedAt = Date.now();
      const sentAt = seq;
      listGlossaryEntries(projectPath, mine.signal)
        .then(
          (reply) => {
            if (!latest.isCurrent(token) || mine.signal.aborted) return;
            loaded = true;
            const seen = new Set(reply.entries.map((row) => row.id));
            for (const id of [...gone]) if (!seen.has(id)) gone.delete(id);
            let rows = reply.entries.filter((row) => !gone.has(row.id));
            for (const [id, mutation] of mutations) {
              if (mutation.seq <= sentAt) {
                mutations.delete(id);
                continue;
              }
              rows = rows.filter((row) => row.id !== id);
              if (mutation.entry)
                rows = [{ ...mutation.entry, active: true }, ...rows];
            }
            setHeld({
              key,
              status: "ready",
              rows: sortWordRows(rows),
              limit: reply.limit,
            });
          },
          () => {
            if (!latest.isCurrent(token) || mine.signal.aborted || loaded)
              return;
            setHeld((prev) => ({
              key,
              status: "failed",
              rows: [],
              limit: prev.key === key ? prev.limit : DEFAULT_LIMIT,
            }));
          },
        )
        .finally(() => {
          if (!latest.isCurrent(token) || mine.signal.aborted) return;
          controller = null;
          if (!trailing) return;
          trailing = false;
          fetchOnce();
        });
    };
    const ask = () => {
      if (controller) trailing = true;
      else fetchOnce();
    };
    request.current = ask;
    fetchOnce();

    const stop = onWordListChanged(projectPath, (change) => {
      if (change.kind === "added") {
        mutations.set(change.entry.id, { seq: ++seq, entry: change.entry });
        gone.delete(change.entry.id);
        flushSync(() =>
          setHeld((prev) =>
            prev.key === key && prev.status === "ready"
              ? {
                  ...prev,
                  rows: [
                    { ...change.entry, active: true },
                    ...prev.rows.filter((row) => row.id !== change.entry.id),
                  ],
                }
              : prev,
          ),
        );
      } else {
        mutations.set(change.id, { seq: ++seq });
        setHeld((prev) =>
          prev.key === key
            ? {
                ...prev,
                rows: prev.rows.filter((row) => row.id !== change.id),
              }
            : prev,
        );
      }
      ask();
    });

    const again = () => {
      if (Date.now() - startedAt < WORD_LIST_REFETCH_MS) return;
      ask();
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") again();
    };
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      stop();
      window.removeEventListener("focus", again);
      document.removeEventListener("visibilitychange", onVisible);
      latest.invalidate();
      controller?.abort();
      request.current = () => undefined;
    };
  }, [enabled, projectPath, projectEpoch, key, latest]);

  const retry = useCallback(() => {
    setHeld((prev) => ({ ...prev, status: "loading", rows: [] }));
    request.current();
  }, []);

  const remove = useCallback((row: WordRow) => {
    if (removing.current.has(row.id)) return;
    removing.current.add(row.id);
    setHeld((prev) => ({
      ...prev,
      rows: prev.rows.filter((one) => one.id !== row.id),
    }));
    void removeWordFromList(scope.current, row, {
      returnFocus: () => restoredFocus(row.id, shownIds.has(row.id)),
    }).then((outcome) => {
      // The server answered: a later list is the truth, Undo's included.
      removing.current.delete(row.id);
      if (outcome !== "failed") return;
      setHeld((prev) =>
        prev.rows.some((one) => one.id === row.id)
          ? prev
          : { ...prev, rows: sortWordRows([...prev.rows, row]) },
      );
    });
  }, []);

  const apply = useCallback(() => {
    void execute("transcript.applyWordList", {});
  }, []);

  useEffect(() => {
    if (seenHead.current === head) return;
    seenHead.current = head;
    request.current();
  }, [head]);

  useEffect(() => {
    if (wasApplying.current && !applying) request.current();
    wasApplying.current = applying;
  }, [applying]);

  const state: WordListState =
    held.key === key && enabled
      ? { status: held.status, rows: held.rows, limit: held.limit }
      : { status: "loading", rows: [], limit: DEFAULT_LIMIT };
  return { state, retry, remove, apply, applying };
}
