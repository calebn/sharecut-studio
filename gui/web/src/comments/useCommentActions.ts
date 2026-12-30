import { errorMessage } from "../utils/apiError";
/**
 * Shared resolve / reply / action-item mutations for host project comments.
 */

import { useCallback, useState } from "react";
import { addCommentReply, setCommentActionDone } from "../api";
import { execute } from "../commands/execute";
import { timesHead } from "../document/timesHead";
import { type CommentRole, shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { hostCauseNow } from "../state/hostReach";
import { useDaw } from "../state/useDaw";
import type { HistoryEntryId, TimelineComment } from "../types/project";
import { commitCommentActor } from "../utils/commentAuthor";
import { isKept, newPostKey } from "../utils/keptPost";
import { keptLine } from "./keptLine";

/** Sets a comment's resolved state through the command bus; throws the reason when it is refused. */
export async function setCommentResolved(
  commentId: string,
  resolved: boolean,
  by: string,
): Promise<void> {
  const result = await execute("comment.resolve", { commentId, resolved, by });
  if (result.status !== "ok") {
    throw new Error(
      result.status === "disabled" ? result.reason : "Resolve unavailable",
    );
  }
}

// These outlive the reply field, as its text does (`useItemDrafts`). A reply sent again after a failure
// keeps its key, so a try that landed without its answer is not made twice.
const attempts = new Map<string, string>();
/** The show whose times each reply was typed against. */
const readAt = new Map<string, HistoryEntryId | null>();

export function useCommentActions(opts: {
  role: CommentRole;
  author?: string;
  setAuthor?: (name: string) => void;
}): {
  busy: boolean;
  error: string | null;
  setError: (msg: string | null) => void;
  resolve: (c: TimelineComment, resolved: boolean) => Promise<boolean>;
  /** Call when a reply to *c* changes, with its text until then: its times are those of the show when the first is typed. */
  typing: (c: TimelineComment, before: string) => void;
  reply: (
    c: TimelineComment,
    body: string,
    onError?: (msg: string) => void,
  ) => Promise<boolean>;
  toggleAction: (
    c: TimelineComment,
    actionId: string,
    done: boolean,
  ) => Promise<void>;
  refresh: () => Promise<void>;
} {
  const { projectPath } = useDaw((s) => ({ projectPath: s.projectPath }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { role, author, setAuthor } = opts;
  const guest = role === "guest";
  const typing = useCallback(
    (c: TimelineComment, before: string) => {
      if (!/\d:\d/.test(before))
        readAt.set(JSON.stringify([projectPath, c.id]), timesHead());
    },
    [projectPath],
  );

  const actor = useCallback(
    () => commitCommentActor(author, role, setAuthor),
    [author, role, setAuthor],
  );

  const wrap = useCallback(
    async (
      fn: () => Promise<void>,
      onError: (msg: string) => void = setError,
    ): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        await fn();
        return true;
      } catch (e) {
        onError(errorMessage(e, undefined, { guest }));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [guest],
  );

  const resolve = useCallback(
    async (c: TimelineComment, resolved: boolean) => {
      const by = actor();
      return wrap(() => setCommentResolved(c.id, resolved, by));
    },
    [actor, wrap],
  );

  const reply = useCallback(
    async (
      c: TimelineComment,
      body: string,
      onError?: (msg: string) => void,
    ) => {
      const text = body.trim();
      if (!text) {
        setError("Reply body is required");
        return false;
      }
      const by = actor();
      const signature = JSON.stringify([projectPath, c.id, by, text]);
      const postKey = attempts.get(signature) ?? newPostKey();
      attempts.set(signature, postKey);
      return wrap(async () => {
        const sent = await addCommentReply(projectPath, c.id, {
          body: text,
          author: by,
          postKey,
          timesHeadId: readAt.get(JSON.stringify([projectPath, c.id])) ?? null,
        });
        attempts.delete(signature);
        const token = shareTokenFromKey(projectPath);
        const { announceStatus } = useDawStore.getState();
        if (token && isKept(sent)) {
          announceStatus(keptLine("Reply", hostCauseNow(token)));
        } else {
          announceStatus("Reply posted", { toast: false });
        }
      }, onError);
    },
    [actor, projectPath, wrap],
  );

  const toggleAction = useCallback(
    async (c: TimelineComment, actionId: string, done: boolean) => {
      const by = actor();
      await wrap(async () => {
        await setCommentActionDone(projectPath, c.id, actionId, { done, by });
      });
    },
    [actor, projectPath, wrap],
  );

  return {
    busy,
    error,
    setError,
    resolve,
    typing,
    reply,
    toggleAction,
    refresh: async () => undefined,
  };
}
