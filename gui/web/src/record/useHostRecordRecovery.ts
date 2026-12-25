import { useEffect, useRef } from "react";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { useRecordHostStore } from "./hostStore";
import { attentionCopy, receivedCopy, recoveryEvents } from "./recoveryModel";
import type { InboxItem, RecordSessionSummary } from "./types";
import { useRecordSessionFeed } from "./useRecordSessionFeed";

/**
 * Host-wide watcher for ended recording sessions across every Studio stage.
 * Publishes the latest session list to `useRecordHostStore`, polls only while
 * an ended session still owes audio, and announces transitions ("Recording
 * received from {Name}." / "Recording from {Name} needs attention…") wherever
 * the host currently is.
 */
export function useHostRecordRecovery(
  projectPath: string | null,
  enabled: boolean,
): void {
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const historyHead = useDawStore((s) => s.project?.history?.head_id ?? "");
  const refreshTick = useRecordHostStore((s) => s.recoveryRefreshTick);
  const rev = useDawStore((s) => s.recordSessionsRev);
  const refreshKey = `${projectEpoch}:${historyHead}:${refreshTick}:${rev}`;

  const { sessions, inboxOther, inboxCheckedAt, now, loaded } =
    useRecordSessionFeed(projectPath, enabled, refreshKey);

  useEffect(() => {
    useRecordHostStore
      .getState()
      .setRecoveryFeedActive(enabled && !!projectPath);
    return () => {
      const store = useRecordHostStore.getState();
      store.setRecoveryFeedActive(false);
      store.setRecoverySessions(null, [], 0);
    };
  }, [enabled, projectPath]);

  const prev = useRef<{
    projectPath: string;
    sessions: readonly RecordSessionSummary[];
    inboxOther: readonly InboxItem[];
  } | null>(null);

  useEffect(() => {
    if (!enabled || !projectPath) {
      prev.current = null;
      return;
    }
    if (!loaded) {
      return;
    }
    useRecordHostStore
      .getState()
      .setRecoverySessions(
        projectPath,
        sessions,
        now,
        inboxOther,
        inboxCheckedAt,
      );
    if (prev.current === null || prev.current.projectPath !== projectPath) {
      prev.current = { projectPath, sessions, inboxOther };
      return;
    }
    const events = recoveryEvents(
      prev.current.sessions,
      sessions,
      prev.current.inboxOther,
      inboxOther,
      now,
    );
    prev.current = { projectPath, sessions, inboxOther };
    if (events.length === 0) {
      return;
    }
    const { announceStatus, stage } = useDawStore.getState();
    let anyReceived = false;
    for (const event of events) {
      if (event.kind === "received") {
        anyReceived = true;
        announceStatus(receivedCopy(event.name, event.takesOnly));
      } else {
        announceStatus(attentionCopy(event.name, stage === "record"), {
          tone: "error",
        });
      }
    }
    if (anyReceived) {
      void refreshDocumentProject(projectPath).catch(() => undefined);
    }
  }, [enabled, projectPath, loaded, sessions, inboxOther, inboxCheckedAt, now]);
}
