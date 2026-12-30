import { useEffect, useEffectEvent } from "react";
import { pruneLinkAudio } from "../audio/chunkCache";
import {
  manifestChunkRefs,
  type ProxyManifest,
  type ProxyProjectBasis,
  projectProxyBasis,
} from "../audio/proxyMath";
import { isLocalOriginProject } from "../document/applyDocumentUpdate";
import { hasDocumentDrafts } from "../document/pendingDrafts";
import { mergeOfflineSnapshot } from "../services/offlineQueue/offlineStore";
import { documentActivityBusy } from "../state/documentSendOrder";
import { useHostBackCount } from "../state/hostReach";
import {
  noteGuestManifestUpdating,
  useLiveReviewSync,
} from "../state/liveReviewSync";
import { reportStorageFailure, reportStorageOk } from "../state/storageHealth";
import type { FeedbackToast } from "../state/types";
import type { ProjectView } from "../types/project";

export const MISMATCH_GRACE_MS = 10_000;

export function guestAudioKey(
  isGuest: boolean,
  project: ProjectView | null,
): string {
  if (!isGuest || !project) return "";
  return JSON.stringify([
    Object.values(project.clips.tracks).map((rows) =>
      rows.map((c) => [
        c.id,
        c.track_id,
        c.source_id,
        c.source_start,
        c.source_end,
        c.join_in_mode,
        c.join_borrow_sec,
        c.mute_regions,
        c.ignored_word_regions,
        c.timing,
      ]),
    ),
    project.tracks.map((t) => [t.id, t.muted, t.timeline_empty]),
  ]);
}

export function hasActionableToast(toast: FeedbackToast | null): boolean {
  return (
    toast !== null &&
    (toast.undo !== null ||
      toast.reverse !== null ||
      toast.reopen !== undefined ||
      toast.action !== null ||
      toast.gesture)
  );
}

export function audibleSnapshotKey(
  project: ProjectView,
  clipsByTrack: Readonly<Record<string, readonly unknown[]>>,
  volumeByTrack: Readonly<Record<string, readonly unknown[]>>,
): string {
  return JSON.stringify([
    clipsByTrack,
    volumeByTrack,
    project.tracks.map((track) => [
      track.id,
      track.gain_db,
      track.fader_db ?? 0,
      track.muted,
    ]),
  ]);
}

export function mayAnnounceEpisodeUpdate(
  state: {
    isPlaying: boolean;
    sourcePreview: unknown;
    feedbackToast: FeedbackToast | null;
  },
  project: ProjectView,
  projectPath: string,
): boolean {
  return (
    state.isPlaying &&
    state.sourcePreview === null &&
    !isLocalOriginProject(project) &&
    !hasDocumentDrafts() &&
    !documentActivityBusy(projectPath) &&
    !hasActionableToast(state.feedbackToast)
  );
}

export function updatingMark(
  shareToken: string | null,
): (updating: boolean) => void {
  let marked = false;
  return (updating) => {
    if (!shareToken || marked === updating) return;
    marked = updating;
    noteGuestManifestUpdating(shareToken, updating);
  };
}

export function saveOfflineCopy(
  token: string,
  project: ProjectView,
  manifest: ProxyManifest,
  keyOf: (basis: ProxyProjectBasis) => string,
  basisKey: string,
  stillCurrent: () => boolean,
): void {
  void mergeOfflineSnapshot(
    token,
    { project, manifest },
    {
      matchesSavedProject: (saved) => {
        try {
          return keyOf(projectProxyBasis(saved as ProjectView)) === basisKey;
        } catch {
          return false;
        }
      },
    },
  )
    .then(
      (written) => {
        if (written) reportStorageOk("snapshot");
        if (written && stillCurrent())
          return pruneLinkAudio(token, manifestChunkRefs(manifest));
      },
      (error: unknown) => reportStorageFailure("snapshot", error),
    )
    .catch(() => undefined);
}

export function sameAudio<
  T extends {
    path: string;
    epoch: number;
    key: string;
    mode: string;
    manifest: ProxyManifest;
  },
>(held: T | null, next: T): T {
  return held &&
    held.path === next.path &&
    held.epoch === next.epoch &&
    held.key === next.key &&
    held.mode === next.mode &&
    held.manifest.revision === next.manifest.revision
    ? held
    : next;
}

/** Calls `onBack` when the host answers again, the live connection returns or the device comes online. */
export function useShareBack(token: string | null, onBack: () => void): void {
  const hostBackCount = useHostBackCount(token);
  const wsConnected = useLiveReviewSync(token).wsConnected;
  const back = useEffectEvent(onBack);

  useEffect(() => {
    if (hostBackCount > 0) back();
  }, [hostBackCount]);

  useEffect(() => {
    if (wsConnected === true) back();
  }, [wsConnected]);

  useEffect(() => {
    if (!token) return;
    const onOnline = () => back();
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, [token]);
}
