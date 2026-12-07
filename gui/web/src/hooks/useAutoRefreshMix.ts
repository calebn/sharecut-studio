import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { cancelRenderPreview } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { hasPendingMixEdit, subscribeMixLanes } from "../commands/trackMix";
import type { ExecuteResult } from "../commands/types";
import { canRefreshMix } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useDocumentBusy } from "../state/useDocumentBusy";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { projectHasSourceAudio } from "../utils/projectMedia";
import { mixRebuildKey, staleRenderBreakdown } from "../utils/staleRender";
import { toastCopy } from "../utils/toastCatalog";
import { autoMixPaused } from "./autoMixPref";
import { useStaleRenderBreakdown } from "./useStaleRenderBreakdown";

/** Quiet time after an edit during a burst before the trailing mix rebuild runs. */
export const AUTO_MIX_DEBOUNCE_MS = 1500;
/** Waits before each retry of a rebuild that failed or left the mix behind. */
export const AUTO_MIX_RETRY_MS: readonly number[] = [1000, 2000, 4000];
/** Wait before asking again after another run held the slot. */
const BUSY_RECHECK_MS = 1000;
const STILL_BEHIND = "The mix is still out of date.";

type Attempt = {
  epoch: number;
  key: string;
  editHead: string | null;
  failures: number;
  launched: boolean;
  retryAt: number | null;
  exhausted: boolean;
};

function editHeadOf(project: {
  history: { head_id: string; edit_head_id?: string };
}): string {
  return project.history.edit_head_id ?? project.history.head_id;
}

function useMixEditPending(): boolean {
  return useSyncExternalStore(subscribeMixLanes, hasPendingMixEdit);
}

function failureReason(result: ExecuteResult | undefined): string | null {
  if (result === undefined || result.status === "ok") {
    return null;
  }
  return result.status === "disabled" ? result.reason : "Refresh failed";
}

/**
 * Rebuilds the mix on its own whenever a change leaves it behind (open with no
 * mix, an edit, a gain, mute or FX change, an alignment move), so the host
 * never has to click Refresh. The rebuild is the same single-flight
 * `render.refreshMix` the manual command runs; playback keeps using the live
 * per-track audio or the last good mix while it runs.
 *
 * A state is the mix's stale key plus the document's edit head, so a mute or
 * level change that lands while an earlier rebuild ran is a new state. No
 * rebuild starts while an edit is still being saved, so it never races the
 * save. A single quiet change starts rebuilding at once (leading edge). Rapid
 * follow-up changes within `AUTO_MIX_DEBOUNCE_MS` cooperatively cancel any
 * in-flight automatic rebuild (never a manual one) and coalesce into one
 * trailing rebuild. A rebuild that fails, or leaves the same state behind, is
 * retried after `AUTO_MIX_RETRY_MS`; then the player says it could not update.
 */
export function useAutoRefreshMix(enabled: boolean): void {
  const project = useDawStore((s) => s.project);
  const projectPath = useDawStore((s) => s.projectPath);
  const guestMode = useDawStore((s) => s.guestMode);
  const shareCapabilities = useDawStore((s) => s.shareCapabilities);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const renderBusy = useDawStore((s) => s.renderPreviewBusy);
  const renderPreviewManual = useDawStore((s) => s.renderPreviewManual);
  const renderPreviewOwnJobId = useDawStore((s) => s.renderPreviewOwnJobId);
  const failed = useDawStore((s) => s.mixRefreshFailed);
  const slotBusy = useDawStore(
    (s) =>
      isPipelineSlotBusy(s.pipelineJob) || isPipelineSlotBusy(s.activityJob),
  );
  const documentBusy = useDocumentBusy(projectPath);
  const mixEditPending = useMixEditPending();
  const gated = documentBusy || mixEditPending;
  const [recheck, setRecheck] = useState(0);
  const breakdown = useStaleRenderBreakdown(project);
  const key =
    project && projectHasSourceAudio(project) ? mixRebuildKey(breakdown) : null;
  const editHead = project ? editHeadOf(project) : null;
  const epochRef = useRef<number>(projectEpoch);
  const lastKey = useRef<string | null>(null);
  const attempt = useRef<Attempt | null>(null);
  const cooldownUntil = useRef<number | null>(null);
  const cancelSentForJob = useRef<string | null>(null);
  const allowed =
    enabled && canRefreshMix(projectPath, guestMode, shareCapabilities);

  useEffect(() => {
    if (epochRef.current !== projectEpoch) {
      epochRef.current = projectEpoch;
      lastKey.current = null;
      attempt.current = null;
      cooldownUntil.current = null;
      cancelSentForJob.current = null;
    }
    if (key == null) {
      // A fresh mix forgets the tried state; keep cooldownUntil so a quick
      // follow-up edit after a fast leading-edge rebuild still debounces.
      lastKey.current = null;
      attempt.current = null;
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
      return;
    }
    if (!allowed || autoMixPaused()) {
      return;
    }
    let current = attempt.current;
    if (
      !current ||
      current.epoch !== projectEpoch ||
      current.key !== key ||
      current.editHead !== editHead
    ) {
      current = {
        epoch: projectEpoch,
        key,
        editHead,
        failures: 0,
        launched: false,
        retryAt: null,
        exhausted: false,
      };
      attempt.current = current;
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
    } else if (current.exhausted) {
      if (failed != null) {
        return;
      }
      current.exhausted = false;
      current.failures = 0;
      current.launched = false;
      current.retryAt = null;
    }
    const now = Date.now();
    const keyChanged = key !== lastKey.current;
    lastKey.current = key;
    const retrying = current.launched && current.retryAt != null;
    if (current.launched && !retrying) {
      return;
    }
    if (renderBusy) {
      if (keyChanged || cooldownUntil.current == null) {
        cooldownUntil.current = now + AUTO_MIX_DEBOUNCE_MS;
      }
      if (
        !renderPreviewManual &&
        renderPreviewOwnJobId != null &&
        cancelSentForJob.current !== renderPreviewOwnJobId
      ) {
        cancelSentForJob.current = renderPreviewOwnJobId;
        current.launched = false;
        current.retryAt = null;
        void cancelRenderPreview(projectPath, renderPreviewOwnJobId).catch(
          () => {},
        );
      }
      return;
    }
    if (slotBusy || gated) {
      return;
    }

    const settle = (result: ExecuteResult | undefined) => {
      if (attempt.current !== current || current.exhausted) {
        return;
      }
      const outcome =
        result?.status === "disabled" ? (result.outcome ?? "failed") : "ok";
      if (outcome === "busy" || outcome === "cancelled") {
        current.launched = false;
        current.retryAt = null;
        window.setTimeout(() => setRecheck((n) => n + 1), BUSY_RECHECK_MS);
        return;
      }
      if (outcome === "ok") {
        const latest = useDawStore.getState().project;
        const stillBehind =
          latest != null &&
          projectHasSourceAudio(latest) &&
          mixRebuildKey(staleRenderBreakdown(latest)) === current.key &&
          editHeadOf(latest) === current.editHead;
        if (!stillBehind) {
          return;
        }
      }
      const reason = failureReason(result) ?? STILL_BEHIND;
      current.failures += 1;
      const delay = AUTO_MIX_RETRY_MS[current.failures - 1];
      if (delay === undefined) {
        current.exhausted = true;
        const store = useDawStore.getState();
        store.setMixRefreshFailed({
          epoch: current.epoch,
          key: current.key,
          editHead: current.editHead,
          reason,
        });
        store.announceStatus(toastCopy("host.mixUpdateFailed", reason), {
          tone: "error",
        });
        return;
      }
      current.retryAt = Date.now() + delay;
      window.setTimeout(() => setRecheck((n) => n + 1), delay);
    };
    const launch = () => {
      current.launched = true;
      current.retryAt = null;
      cooldownUntil.current = Date.now() + AUTO_MIX_DEBOUNCE_MS;
      void executePointerCommand("render.refreshMix", { auto: true }).then(
        settle,
        (error: unknown) =>
          settle({
            status: "disabled",
            reason: error instanceof Error ? error.message : String(error),
            outcome: "failed",
          }),
      );
    };

    if (retrying) {
      if (now >= (current.retryAt ?? 0)) {
        launch();
      }
      return;
    }
    if (cooldownUntil.current == null || now >= cooldownUntil.current) {
      launch();
      return;
    }
    if (keyChanged) {
      cooldownUntil.current = now + AUTO_MIX_DEBOUNCE_MS;
    }
    const remainingMs = Math.max(0, cooldownUntil.current - now);
    const timer = window.setTimeout(launch, remainingMs);
    return () => window.clearTimeout(timer);
  }, [
    allowed,
    key,
    editHead,
    projectPath,
    projectEpoch,
    renderBusy,
    renderPreviewManual,
    renderPreviewOwnJobId,
    slotBusy,
    gated,
    failed,
    recheck,
  ]);
}
