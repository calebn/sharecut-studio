import { useCallback, useEffect, useRef, useState } from "react";
import { loadFeed, sendFeedEdit, sendFeedWrite } from "../../api";
import type {
  FeedEdit,
  FieldKey,
  FieldValue,
  Fix,
  PinAuthor,
  Served,
  WriteRequest,
} from "../../types/feedView";
import { feedErrorText, isFieldChanged } from "./feedErrors";
import { type FeedAccess, fixBlock, previewEdit } from "./feedLogic";

/** Text the host refused because the value is a newer one. It stays until it is sent or dismissed. */
export type KeptText = { key: FieldKey; text: string; reason: string };

/** By project path, so that leaving Deliver and coming back loses no typed text. */
const keptTexts = new Map<string, readonly KeptText[]>();

export type FeedLoad = "loading" | "ready" | "error";

export type FeedData = {
  load: FeedLoad;
  served: Served | null;
  request: WriteRequest | undefined;
  /** The last thing that went wrong, in plain words. The next action clears it. */
  problem: string | null;
  /** Sends one edit or command in the vocabulary the CLI and MCP share. */
  act: (fix: Fix) => void;
  /** Reads the listing again without blanking it, such as after an export. */
  refresh: () => void;
  /** Replaces the listing atomically with a fresh response returned by a sibling route. */
  applyServed?: (next: Served) => void;
  dismissProblem: () => void;
  kept?: readonly KeptText[];
  dropKept?: (key: FieldKey) => void;
};

type Options = {
  /** Who is looking. A guest's values are marked as a guest's until the service answers, and a fix this link may not start is dropped here too. */
  access: FeedAccess;
  /** Reload when this changes, such as the project's history head or the finish of an export. */
  refreshKey?: string;
  /** A command only the host's app can run, such as exporting. */
  onCommand?: (fix: Fix) => void;
};

const SHOW_KEY = "show";

/** An edit the view shows ahead of the service, with the author its pin will carry. */
type Preview = { edit: FeedEdit; by: PinAuthor };

/** The edit a show command stands for; the service takes both as a set of `show`. */
function showEdit(fix: Fix): FeedEdit | null {
  if (fix.kind !== "command") return null;
  if (fix.command === "create_show" && fix.args?.title)
    return { op: "set", key: SHOW_KEY, value: fix.args.title };
  if (fix.command === "link_show" && fix.args?.id)
    return { op: "set", key: SHOW_KEY, value: fix.args.id, link: true };
  return null;
}

/**
 * The Podcast listing from the service for one project path, or one share key. A new path needs a new hook, so mount it with the path as its key. Edits and the
 * write go out one at a time. A set value shows at once as pinned, and each answer replaces
 * the view with the service's own, so the screen never keeps a guess.
 */
export function useFeed(
  projectPath: string | null,
  { access, refreshKey, onCommand }: Options,
): FeedData {
  const [load, setLoad] = useState<FeedLoad>("loading");
  const [served, setServed] = useState<Served | null>(null);
  const [request, setRequest] = useState<WriteRequest | undefined>();
  const [problem, setProblem] = useState<string | null>(null);
  const [kept, setKept] = useState<readonly KeptText[]>(
    () => keptTexts.get(projectPath ?? "") ?? [],
  );
  const truth = useRef<Served | null>(null);
  const waiting = useRef<Preview[]>([]);
  /** Edits the command queue accepted but has not applied: they keep showing until the history head moves. */
  const parked = useRef<Preview[]>([]);
  const chain = useRef<Promise<void>>(Promise.resolve());
  /** Every enqueue and every answer bumps this, so a read that started earlier never lands over a newer view. */
  const latestRead = useRef(0);
  /** The history head moved since the last read, so queued edits have had their chance to land. */
  const moved = useRef(false);
  /** What the last failed read said, so a good one takes back that and not a failed edit's. */
  const readProblem = useRef<string | null>(null);
  const path = useRef(projectPath);
  const by = access === "host" ? "person" : "guest";

  const show = useCallback((next: Served | null) => {
    truth.current = next;
    setServed(
      next && {
        ...next,
        view: [...parked.current, ...waiting.current].reduce(
          (view, one) => previewEdit(view, one.edit, one.by),
          next.view,
        ),
      },
    );
  }, []);

  const keep = useCallback(
    (key: FieldKey, one: KeptText | null) => {
      if (projectPath === null) return;
      const others = (keptTexts.get(projectPath) ?? []).filter(
        (other) => other.key !== key,
      );
      const next = one ? [...others, one] : others;
      keptTexts.set(projectPath, next);
      setKept(next);
    },
    [projectPath],
  );

  /** The text the host refused is saved after all, so there is nothing left to keep. */
  const dropSaved = useCallback(
    (edit: FeedEdit) => {
      const one = keptTexts
        .get(projectPath ?? "")
        ?.find(({ key }) => key === edit.key);
      if (one && edit.op === "set" && edit.value === one.text)
        keep(edit.key, null);
    },
    [projectPath, keep],
  );

  /** What an edit begun now is based on: our own last edit of the value, else what the service holds. */
  const seenOf = useCallback((key: FieldKey): FieldValue | null | undefined => {
    const own = [...parked.current, ...waiting.current].findLast(
      (one) => one.edit.key === key,
    )?.edit;
    if (own) return own.op === "set" ? own.value : null;
    const fact = truth.current?.view.item[key];
    if (!fact) return undefined;
    return fact.source.kind === "pinned" ? fact.value : null;
  }, []);

  const read = useCallback(
    async (quiet: boolean) => {
      if (projectPath === null) return;
      const mine = ++latestRead.current;
      try {
        const next = await loadFeed(projectPath);
        if (mine !== latestRead.current || path.current !== projectPath) return;
        if (quiet && moved.current) {
          moved.current = false;
          parked.current = [];
        }
        show(next);
        setLoad("ready");
        const past = readProblem.current;
        readProblem.current = null;
        setProblem((shown) => (shown === past ? null : shown));
      } catch (error) {
        if (mine !== latestRead.current || path.current !== projectPath) return;
        readProblem.current = feedErrorText(error, access);
        setProblem(readProblem.current);
        if (!quiet || !truth.current) setLoad("error");
      }
    },
    [projectPath, show, access],
  );

  useEffect(() => {
    path.current = projectPath;
    // oxlint-disable-next-line react/set-state-in-effect -- reading the service is the external system; state is set only after the awaited answer
    void read(false);
    return () => {
      latestRead.current += 1;
    };
  }, [projectPath, read]);

  // Show details are saved with the show, so a change to them moves no history here.
  useEffect(() => {
    const again = () => {
      if (truth.current) void read(true);
    };
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [read]);

  const first = useRef(refreshKey);
  useEffect(() => {
    if (refreshKey === first.current) return;
    first.current = refreshKey;
    moved.current = true;
    void read(true);
  }, [refreshKey, read]);

  const enqueue = useCallback(
    (
      task: () => Promise<Served | null>,
      edit: Preview | null,
      writing: boolean,
    ) => {
      if (projectPath === null) return;
      setProblem(null);
      if (edit) {
        waiting.current = [...waiting.current, edit];
        show(truth.current);
      }
      if (writing) setRequest("writing");
      latestRead.current += 1;
      chain.current = chain.current.then(async () => {
        if (path.current !== projectPath) return;
        try {
          const next = await task();
          if (edit) waiting.current = waiting.current.slice(1);
          if (path.current !== projectPath) return;
          latestRead.current += 1;
          if (next === null && edit) parked.current = [...parked.current, edit];
          if (edit) dropSaved(edit.edit);
          show(next ?? truth.current);
          if (writing) setRequest(undefined);
        } catch (error) {
          if (edit) waiting.current = waiting.current.slice(1);
          if (path.current !== projectPath) return;
          show(truth.current);
          readProblem.current = null;
          const typed = edit?.edit.op === "set" ? edit.edit.value : undefined;
          if (edit && isFieldChanged(error)) void read(true);
          if (edit && isFieldChanged(error) && typeof typed === "string")
            keep(edit.edit.key, {
              key: edit.edit.key,
              text: typed,
              reason: error.message,
            });
          else setProblem(feedErrorText(error, access));
          if (writing) setRequest("failed");
        }
      });
    },
    [projectPath, show, access, read, keep, dropSaved],
  );

  const act = useCallback(
    (fix: Fix) => {
      if (projectPath === null) return;
      const blocked = fixBlock(access, fix);
      if (blocked) {
        setProblem(blocked);
        return;
      }
      const edit = fix.kind === "edit" ? fix.edit : showEdit(fix);
      if (edit) {
        const author = fix.kind === "edit" && fix.by ? fix.by : by;
        const seen = seenOf(edit.key);
        enqueue(
          () => sendFeedEdit(projectPath, edit, author, seen),
          { edit, by: author },
          false,
        );
        return;
      }
      if (fix.kind === "command" && fix.command === "write_feed")
        enqueue(() => sendFeedWrite(projectPath), null, true);
      else if (fix.kind === "command") onCommand?.(fix);
    },
    [projectPath, enqueue, onCommand, by, access, seenOf],
  );

  return {
    load,
    served,
    request,
    problem,
    act,
    refresh: useCallback(() => {
      setProblem(null);
      setLoad((now) => (now === "error" ? "loading" : now));
      void read(true);
    }, [read]),
    applyServed: useCallback(
      (next: Served) => {
        latestRead.current += 1;
        show(next);
        setLoad("ready");
      },
      [show],
    ),
    dismissProblem: useCallback(() => setProblem(null), []),
    kept,
    dropKept: useCallback((key: FieldKey) => keep(key, null), [keep]),
  };
}
