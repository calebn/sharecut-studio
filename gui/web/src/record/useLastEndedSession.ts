import { useCallback, useMemo } from "react";
import { useRecordHostStore } from "./hostStore";
import { type GroupRow, groupRows } from "./inboxModel";
import {
  endedSessionsToDisplay,
  newestEnded,
  sessionsOwingAudio,
} from "./recoveryModel";
import type { InboxItem, RecordSessionSummary } from "./types";
import { useRecordSessionFeed } from "./useRecordSessionFeed";

const NONE: readonly RecordSessionSummary[] = [];
const NO_INBOX: {
  inboxOther: readonly InboxItem[];
  inboxCheckedAt: string | null;
} = { inboxOther: [], inboxCheckedAt: null };

/**
 * Ended sessions for the Record stage. Reads from the app-wide recovery feed
 * in `useRecordHostStore` when it is mounted (avoiding duplicate fetches), and
 * falls back to a local `useRecordSessionFeed` when RecordStage runs standalone.
 * `session` is the newest ended session worth summarising; `sessions` holds all
 * loaded sessions; `recoverySessions` holds ended sessions still owing audio.
 */
export function useLastEndedSession(
  projectPath: string | null,
  enabled: boolean,
): {
  session: RecordSessionSummary | null;
  sessions: readonly RecordSessionSummary[];
  recoverySessions: readonly RecordSessionSummary[];
  /** The feed's time, which every line is told at. */
  now: number;
  /** Stored recordings no card carries, and when the inbox was last checked. */
  inbox: { rows: GroupRow[]; checkedAt: string | null };
  refresh: () => void;
} {
  const feedActive = useRecordHostStore((s) => s.recoveryFeedActive);
  const storeProject = useRecordHostStore((s) => s.recoverySessionsProject);
  const storeSessions = useRecordHostStore((s) => s.recoverySessions);
  const storeInboxOther = useRecordHostStore((s) => s.recoveryInboxOther);
  const storeCheckedAt = useRecordHostStore((s) => s.recoveryInboxCheckedAt);
  const storeNow = useRecordHostStore((s) => s.recoveryNow);
  const bumpRecoveryRefresh = useRecordHostStore((s) => s.bumpRecoveryRefresh);

  const local = useRecordSessionFeed(projectPath, enabled && !feedActive);
  const { sessions: localSessions, refresh: localRefresh } = local;

  const sessions =
    !enabled || !projectPath
      ? NONE
      : feedActive
        ? storeProject === projectPath
          ? storeSessions
          : NONE
        : localSessions;
  const shared =
    storeProject === projectPath
      ? { inboxOther: storeInboxOther, inboxCheckedAt: storeCheckedAt }
      : NO_INBOX;
  const { inboxOther, inboxCheckedAt } = !enabled
    ? NO_INBOX
    : feedActive
      ? shared
      : local;

  const now = feedActive ? storeNow : local.now;

  const session = useMemo(() => newestEnded(sessions), [sessions]);
  const recoverySessions = useMemo(
    () => sessionsOwingAudio(sessions),
    [sessions],
  );
  const refresh = useCallback(() => {
    if (feedActive) {
      bumpRecoveryRefresh();
    } else {
      localRefresh();
    }
  }, [feedActive, bumpRecoveryRefresh, localRefresh]);

  const inbox = useMemo(
    () => ({
      rows: groupRows(sessions, inboxOther, now),
      checkedAt: inboxCheckedAt,
    }),
    [sessions, inboxOther, inboxCheckedAt, now],
  );

  return { session, sessions, recoverySessions, now, inbox, refresh };
}

/** The ended sessions with a card; none until the room lookup has answered. */
export function useDisplayedSessions(
  sessions: readonly RecordSessionSummary[],
  lookup: "checking" | "failed" | "none" | "found",
  now: number,
): RecordSessionSummary[] {
  const kept = useRecordHostStore((s) => s.stoppedSessionIds);
  return useMemo(
    () =>
      lookup === "none" || lookup === "found"
        ? endedSessionsToDisplay(sessions, lookup === "found", now, kept)
        : [],
    [sessions, lookup, now, kept],
  );
}
