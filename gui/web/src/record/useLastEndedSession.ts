import { useCallback, useMemo } from "react";
import { useRecordHostStore } from "./hostStore";
import {
  endedSessionsToDisplay,
  newestEnded,
  sessionsOwingAudio,
} from "./recoveryModel";
import type { RecordSessionSummary } from "./types";
import { useRecordSessionFeed } from "./useRecordSessionFeed";

const NONE: readonly RecordSessionSummary[] = [];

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
  refresh: () => void;
} {
  const feedActive = useRecordHostStore((s) => s.recoveryFeedActive);
  const storeProject = useRecordHostStore((s) => s.recoverySessionsProject);
  const storeSessions = useRecordHostStore((s) => s.recoverySessions);
  const bumpRecoveryRefresh = useRecordHostStore((s) => s.bumpRecoveryRefresh);

  const { sessions: localSessions, refresh: localRefresh } =
    useRecordSessionFeed(projectPath, enabled && !feedActive);

  const sessions =
    !enabled || !projectPath
      ? NONE
      : feedActive
        ? storeProject === projectPath
          ? storeSessions
          : NONE
        : localSessions;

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

  return { session, sessions, recoverySessions, refresh };
}

export { endedSessionsToDisplay };
