import { useCallback, useEffect, useRef, useState } from "react";
import { loadHostRecordSessions } from "../api";
import { RECOVERY_POLL_MS, sessionsOwingAudio } from "./recoveryModel";
import type { RecordSessionSummary } from "./types";

type Loaded = {
  projectPath: string;
  sessions: RecordSessionSummary[];
  ok: boolean;
};

const NONE: readonly RecordSessionSummary[] = [];

/**
 * The host's record sessions for the open project, read while `enabled` and
 * again whenever `refreshKey` changes or `refresh` is called. Every read keeps
 * the last good answer on screen until a newer one lands, and an answer from a
 * superseded read is dropped. While an ended session still owes audio the list
 * is read again every few seconds; once every person is received (or a read
 * fails with nothing owed) it stops, and it stops on unmount. A failed first
 * read shows nothing. Empty before the first answer and when `enabled` is false.
 */
export function useRecordSessionFeed(
  projectPath: string | null,
  enabled: boolean,
  refreshKey = "",
): {
  sessions: readonly RecordSessionSummary[];
  loaded: boolean;
  refresh: () => void;
} {
  const [state, setState] = useState<Loaded | null>(null);
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => setRound((n) => n + 1), []);
  const owing = useRef(false);
  useEffect(() => {
    if (!enabled || !projectPath) {
      return;
    }
    let stale = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const again = () => {
      if (!stale && owing.current) {
        timer = setTimeout(() => setRound((n) => n + 1), RECOVERY_POLL_MS);
      }
    };
    loadHostRecordSessions(projectPath).then(
      (sessions) => {
        if (stale) return;
        owing.current = sessionsOwingAudio(sessions).length > 0;
        setState({ projectPath, sessions, ok: true });
        again();
      },
      () => {
        if (stale) return;
        setState((now) =>
          now && now.projectPath === projectPath
            ? now
            : { projectPath, sessions: [], ok: false },
        );
        again();
      },
    );
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [enabled, projectPath, refreshKey, round]);
  // A new project or a switch off clears the list; a refresh keeps it until the answer lands.
  useEffect(
    () => () => {
      owing.current = false;
      setState(null);
    },
    [enabled, projectPath],
  );
  const current = enabled && state?.projectPath === projectPath ? state : null;
  return {
    sessions: current ? current.sessions : NONE,
    loaded: current?.ok === true,
    refresh,
  };
}
