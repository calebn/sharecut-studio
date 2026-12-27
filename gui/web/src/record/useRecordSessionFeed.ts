import { useCallback, useEffect, useRef, useState } from "react";
import { loadHostRecordFeed } from "../api";
import { liveItems, sessionInboxItems } from "./inboxItems";
import {
  LIVE_POLL_MS,
  RECOVERY_POLL_MS,
  sessionsOwingAudio,
} from "./recoveryModel";
import { sessionOwesVideo } from "./sessionVideo";
import type { InboxItem, RecordSessionSummary } from "./types";

type Loaded = {
  projectPath: string;
  sessions: RecordSessionSummary[];
  inboxOther: InboxItem[];
  inboxCheckedAt: string | null;
  ok: boolean;
};

/** The soonest deletion date later than ``now``, so a skewed clock cannot loop. */
function nextDeletion(
  { sessions, inboxOther }: Loaded,
  now: number,
): number | null {
  const later = [...sessions.flatMap(sessionInboxItems), ...inboxOther]
    .map((item) => Date.parse(item.delete_by))
    .filter((at) => at > now);
  return later.length > 0 ? Math.min(...later) : null;
}

/**
 * Something a later pass can still move: a recording in temporary storage on an
 * ended session, or one nothing names that is waiting. An unmatched one that
 * needs attention shows in every episode for up to 14 days, so it never polls.
 */
function stillStored(
  sessions: readonly RecordSessionSummary[],
  inboxOther: readonly InboxItem[],
  now: number,
): boolean {
  return (
    sessions.some(
      (s) =>
        s.state === "ended" && liveItems(sessionInboxItems(s), now).length > 0,
    ) || liveItems(inboxOther, now).some((item) => item.state === "waiting")
  );
}

/** A longer delay makes ``setTimeout`` fire at once. */
const MAX_TIMER_MS = 2 ** 31 - 1;

const NONE: readonly RecordSessionSummary[] = [];
const NO_ITEMS: readonly InboxItem[] = [];

export function useRecordSessionFeed(
  projectPath: string | null,
  enabled: boolean,
  refreshKey = "",
): {
  sessions: readonly RecordSessionSummary[];
  inboxOther: readonly InboxItem[];
  inboxCheckedAt: string | null;
  /** The time the lines are told at: moved on by each load and each deletion date. */
  now: number;
  loaded: boolean;
  refresh: () => void;
} {
  const [state, setState] = useState<Loaded | null>(null);
  const [round, setRound] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const refresh = useCallback(() => setRound((n) => n + 1), []);
  const owing = useRef(false);
  const live = useRef(false);
  useEffect(() => {
    if (!enabled || !projectPath) {
      return;
    }
    let stale = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const bump = () => setRound((n) => n + 1);
    const resume = () => {
      if (!document.hidden) bump();
    };
    const again = (failed = false) => {
      if (stale || !(failed || owing.current || live.current)) return;
      if (document.hidden) {
        document.addEventListener("visibilitychange", resume, { once: true });
        return;
      }
      timer = setTimeout(bump, owing.current ? RECOVERY_POLL_MS : LIVE_POLL_MS);
    };
    loadHostRecordFeed(projectPath).then(
      ({ sessions, inboxOther, inboxCheckedAt }) => {
        if (stale) return;
        owing.current = sessionsOwingAudio(sessions).length > 0;
        const read = Date.now();
        live.current =
          sessions.some((s) => s.state === "open" || sessionOwesVideo(s)) ||
          stillStored(sessions, inboxOther, read);
        setNow(read);
        setState({
          projectPath,
          sessions,
          inboxOther,
          inboxCheckedAt,
          ok: true,
        });
        again();
      },
      () => {
        if (stale) return;
        setNow(Date.now());
        setState((last) =>
          last && last.projectPath === projectPath
            ? last
            : {
                projectPath,
                sessions: [],
                inboxOther: [],
                inboxCheckedAt: null,
                ok: false,
              },
        );
        again(true);
      },
    );
    return () => {
      stale = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [enabled, projectPath, refreshKey, round]);
  // A new project or a switch off clears the list; a refresh keeps it until the answer lands.
  useEffect(
    () => () => {
      owing.current = false;
      live.current = false;
      setState(null);
    },
    [enabled, projectPath],
  );
  const current = enabled && state?.projectPath === projectPath ? state : null;
  const deletion = current ? nextDeletion(current, now) : null;
  // A line goes when its date passes, whether or not the next read succeeds.
  useEffect(() => {
    if (deletion === null) return;
    const timer = setTimeout(
      () => {
        setNow(Date.now());
        setRound((n) => n + 1);
      },
      Math.min(MAX_TIMER_MS, Math.max(0, deletion - Date.now())),
    );
    return () => clearTimeout(timer);
  }, [deletion, now]);
  useEffect(() => {
    const tell = () => setNow(Date.now());
    document.addEventListener("visibilitychange", tell);
    return () => document.removeEventListener("visibilitychange", tell);
  }, []);
  return {
    sessions: current ? current.sessions : NONE,
    inboxOther: current ? current.inboxOther : NO_ITEMS,
    inboxCheckedAt: current?.inboxCheckedAt ?? null,
    now,
    loaded: current?.ok === true,
    refresh,
  };
}
