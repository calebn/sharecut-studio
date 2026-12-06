import { useEffect, useRef } from "react";
import { cancelRenderPreview } from "../api";
import { runPointerCommand } from "../commands/pointer";
import { canRefreshMix } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { projectHasSourceAudio } from "../utils/projectMedia";
import { mixRebuildKey } from "../utils/staleRender";
import { autoMixPaused } from "./autoMixPref";
import { useStaleRenderBreakdown } from "./useStaleRenderBreakdown";

/** Quiet time after an edit during a burst before the trailing mix rebuild runs. */
export const AUTO_MIX_DEBOUNCE_MS = 1500;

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
 * trailing rebuild `AUTO_MIX_DEBOUNCE_MS` after the last edit. A state the
 * rebuild already tried and could not clear is not retried: only a different
 * change (a new key) or the manual command rebuilds again.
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
  const slotBusy = useDawStore(
    (s) =>
      isPipelineSlotBusy(s.pipelineJob) || isPipelineSlotBusy(s.activityJob),
  );
  const breakdown = useStaleRenderBreakdown(project);
  const key =
    project && projectHasSourceAudio(project) ? mixRebuildKey(breakdown) : null;
  const epochRef = useRef<number>(projectEpoch);
  const lastKey = useRef<string | null>(null);
  const attempted = useRef<{ epoch: number; key: string } | null>(null);
  const cooldownUntil = useRef<number | null>(null);
  const cancelSentForJob = useRef<string | null>(null);
  const allowed =
    enabled && canRefreshMix(projectPath, guestMode, shareCapabilities);

  useEffect(() => {
    if (epochRef.current !== projectEpoch) {
      epochRef.current = projectEpoch;
      lastKey.current = null;
      attempted.current = null;
      cooldownUntil.current = null;
      cancelSentForJob.current = null;
    }
    if (key == null) {
      // A fresh mix forgets the tried state; keep cooldownUntil so a quick
      // follow-up edit after a fast leading-edge rebuild still debounces.
      lastKey.current = null;
      attempted.current = null;
      return;
    }
    if (!allowed || autoMixPaused()) {
      return;
    }
    const last = attempted.current;
    if (last && last.epoch === projectEpoch && last.key === key) {
      return;
    }
    const now = Date.now();
    const keyChanged = key !== lastKey.current;
    lastKey.current = key;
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
        attempted.current = null;
        void cancelRenderPreview(projectPath, renderPreviewOwnJobId).catch(
          () => {},
        );
      }
      return;
    }
    if (slotBusy) {
      return;
    }
    if (cooldownUntil.current == null || now >= cooldownUntil.current) {
      attempted.current = { epoch: projectEpoch, key };
      cooldownUntil.current = now + AUTO_MIX_DEBOUNCE_MS;
      runPointerCommand("render.refreshMix", { auto: true });
      return;
    }
    if (keyChanged) {
      cooldownUntil.current = now + AUTO_MIX_DEBOUNCE_MS;
    }
    const remainingMs = Math.max(0, cooldownUntil.current - now);
    const timer = window.setTimeout(() => {
      attempted.current = { epoch: projectEpoch, key };
      cooldownUntil.current = Date.now() + AUTO_MIX_DEBOUNCE_MS;
      runPointerCommand("render.refreshMix", { auto: true });
    }, remainingMs);
    return () => window.clearTimeout(timer);
  }, [
    allowed,
    key,
    projectPath,
    projectEpoch,
    renderBusy,
    renderPreviewManual,
    renderPreviewOwnJobId,
    slotBusy,
  ]);
}
