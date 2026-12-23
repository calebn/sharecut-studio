import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { cancelRenderPreview } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { hasPendingMixEdit, subscribeMixLanes } from "../commands/trackMix";
import type { ExecuteResult } from "../commands/types";
import { canRefreshMix } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useApprovalHeld } from "../state/debleedRuns";
import { useDocumentBusy } from "../state/useDocumentBusy";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { projectHasSourceAudio } from "../utils/projectMedia";
import { mixRebuildKey, staleRenderBreakdown } from "../utils/staleRender";
import { toastCopy } from "../utils/toastCatalog";
import { useAutoMixPaused } from "./autoMixPref";
import { useStaleRenderBreakdown } from "./useStaleRenderBreakdown";

/** Quiet time after an edit during a burst before the trailing mix rebuild runs. */
export const AUTO_MIX_DEBOUNCE_MS = 1500;
export const AUTO_MIX_RETRY_MS: readonly number[] = [1000, 2000, 4000];
export const AUTO_MIX_BUSY_WAIT_MS: readonly number[] = [
  2000, 4000, 8000, 15000,
];
const STILL_BEHIND = "The mix is still out of date.";
const BUSY_REASON = "Another job is still using the mix renderer.";

type Attempt = {
  epoch: number;
  key: string;
  editHead: string | null;
  failures: number;
  busyWaits: number;
  launched: boolean;
  retryAt: number | null;
  exhausted: boolean;
};

export function editHeadOf(project: {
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
 * A single quiet change starts rebuilding immediately (leading edge). Rapid
 * follow-up changes within `AUTO_MIX_DEBOUNCE_MS` cooperatively cancel any
 * in-flight automatic rebuild (never a manual one) and coalesce into one
 * trailing rebuild. No rebuild starts while an edit is still saving. A failed
 * rebuild retries after each `AUTO_MIX_RETRY_MS` wait, then the player says
 * the mix could not update.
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
      isPipelineSlotBusy(s.pipelineJob) ||
      isPipelineSlotBusy(s.activityJob) ||
      isPipelineSlotBusy(s.debleedJob),
  );
  const documentBusy = useDocumentBusy(projectPath);
  const mixEditPending = useMixEditPending();
  const approving = useApprovalHeld();
  const gated = documentBusy || mixEditPending || approving;
  const cancelledJob = useDawStore((s) => s.renderPreviewCancelledJob);
  const paused = useAutoMixPaused();
  const [recheck, setRecheck] = useState(0);
  const breakdown = useStaleRenderBreakdown(project);
  const key =
    project &&
    projectHasSourceAudio(project) &&
    !project.render_status.released_originals
      ? mixRebuildKey(breakdown)
      : null;
  const editHead = project ? editHeadOf(project) : null;
  const epochRef = useRef<number>(projectEpoch);
  const lastKey = useRef<string | null>(null);
  const attempt = useRef<Attempt | null>(null);
  const cooldownUntil = useRef<number | null>(null);
  const cancelSentForJob = useRef<string | null>(null);
  const handledCancel = useRef<string | null>(cancelledJob);
  const parked = useRef<{
    epoch: number;
    key: string;
    editHead: string | null;
  } | null>(null);
  const timers = useRef(new Set<number>());
  const allowed =
    enabled && canRefreshMix(projectPath, guestMode, shareCapabilities);

  useEffect(() => {
    const pending = timers.current;
    return () => {
      for (const id of pending) window.clearTimeout(id);
      pending.clear();
    };
  }, []);

  useEffect(() => {
    if (epochRef.current !== projectEpoch) {
      epochRef.current = projectEpoch;
      lastKey.current = null;
      attempt.current = null;
      parked.current = null;
      handledCancel.current = cancelledJob;
      cooldownUntil.current = null;
      cancelSentForJob.current = null;
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
    }
    if (key == null) {
      // A fresh mix forgets the tried state; keep cooldownUntil so a quick
      // follow-up edit after a fast leading-edge rebuild still debounces.
      lastKey.current = null;
      attempt.current = null;
      parked.current = null;
      handledCancel.current = cancelledJob;
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
      return;
    }
    if (paused) {
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
      attempt.current = null;
      return;
    }
    if (!allowed) {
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
        busyWaits: 0,
        launched: false,
        retryAt: null,
        exhausted: false,
      };
      attempt.current = current;
      parked.current = null;
      if (useDawStore.getState().mixRefreshFailed) {
        useDawStore.getState().setMixRefreshFailed(null);
      }
    } else if (current.exhausted) {
      if (failed != null) {
        return;
      }
      current.exhausted = false;
      current.failures = 0;
      current.busyWaits = 0;
      current.launched = false;
      current.retryAt = null;
      parked.current = null;
    }
    if (cancelledJob != null && cancelledJob !== handledCancel.current) {
      handledCancel.current = cancelledJob;
      if (cancelledJob !== cancelSentForJob.current) {
        parked.current = { epoch: projectEpoch, key, editHead };
      }
    }
    const park = parked.current;
    if (
      park &&
      park.epoch === projectEpoch &&
      park.key === key &&
      park.editHead === editHead
    ) {
      return;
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

    const wake = (ms: number) => {
      const id = window.setTimeout(() => {
        timers.current.delete(id);
        setRecheck((n) => n + 1);
      }, ms);
      timers.current.add(id);
    };
    const giveUp = (reason: string) => {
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
    };
    const settle = (result: ExecuteResult | undefined) => {
      if (attempt.current !== current || current.exhausted) {
        return;
      }
      const outcome =
        result?.status === "disabled" ? (result.outcome ?? "failed") : "ok";
      if (outcome === "cancelled") {
        parked.current = {
          epoch: current.epoch,
          key: current.key,
          editHead: current.editHead,
        };
        return;
      }
      if (outcome === "busy") {
        current.launched = false;
        current.retryAt = null;
        const wait = AUTO_MIX_BUSY_WAIT_MS[current.busyWaits];
        current.busyWaits += 1;
        if (wait === undefined) {
          giveUp(BUSY_REASON);
          return;
        }
        wake(wait);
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
        giveUp(reason);
        return;
      }
      current.retryAt = Date.now() + delay;
      wake(delay);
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
      const left = (current.retryAt ?? 0) - now;
      if (left <= 0) {
        launch();
        return;
      }
      const timer = window.setTimeout(launch, left);
      return () => window.clearTimeout(timer);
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
    paused,
    cancelledJob,
    renderBusy,
    renderPreviewManual,
    renderPreviewOwnJobId,
    slotBusy,
    gated,
    failed,
    recheck,
  ]);
}
