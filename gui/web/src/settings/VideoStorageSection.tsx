import { useId, useRef } from "react";
import { cancelVideoPrepare } from "../api";
import { useRestoreButtonFocus } from "../hooks/useRestoreButtonFocus";
import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { Button, InlineError, Pill, type PillTone } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  setFullHdPreviews,
  useFullHdPreviews,
} from "../video/fullHdPreviewPref";
import {
  APPROACHING_CAP_RATIO,
  CLOUD_SYNC_PROVIDERS,
  type CloudSyncProvider,
  computeVideoCacheBudget,
  describeVideoCacheLocation,
  formatStorageBytes,
  type VideoStorageStatus,
} from "../video/videoStorageModel";
import {
  OtherEpisodePreviews,
  OtherEpisodePreviewsRow,
} from "./OtherEpisodePreviews";
import { useOtherPreviews } from "./useOtherPreviews";
import { useVideoStorage } from "./useVideoStorage";

const SECTION_LABEL = "Video cache";
const NOTHING_TO_CLEAR_REASON = "No unused video cache to clear.";
const EXPORT_USES_PARTS_REASON =
  "A video export is using these parts. Refresh when it ends.";
const REFRESHING_REASON = "Refreshing video cache status.";
const FULL_HD_LABEL = "Play cameras at 1080p";
const FULL_HD_HELP =
  "Sharper playback on this computer. Takes about 2.7 GB for each hour of camera video. Exports are always full quality.";
const FULL_HD_LEFTOVER =
  "The 1080p files made so far stay until you clear unused cache.";
const SAFE_CACHE_NOTE =
  "Your camera files, exports and the previews in use stay.";
const EXPORT_PARTS_NOTE =
  "Export parts make the next video export faster and have a limit of their own.";

function nonNeg(value: number | undefined): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0
    ? value
    : 0;
}

function normalizeCloudSyncProvider(
  raw: string | null | undefined,
): CloudSyncProvider | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim().toLowerCase();
  if (!trimmed) return null;
  for (const candidate of CLOUD_SYNC_PROVIDERS) {
    if (candidate === trimmed) return candidate;
  }
  return "other";
}

function budgetBadge(status: VideoStorageStatus): {
  label: string;
  tone: PillTone;
} {
  if (status === "disk_critical") {
    return { label: "Low disk space", tone: "warning" };
  }
  if (status === "over_cap") {
    return { label: "Over budget", tone: "warning" };
  }
  if (status === "approaching_cap") {
    return { label: "Near budget", tone: "warning" };
  }
  return { label: "Within budget", tone: "ok" };
}

function evictionNotice(bytesFreed: number): string {
  return bytesFreed > 0
    ? `Cleared ${formatStorageBytes(bytesFreed)} of unused video cache.`
    : "No unused video cache was cleared.";
}

function VideoStoragePanel({ projectPath }: { projectPath: string }) {
  const fullHd = useFullHdPreviews();
  const { status, busy, loading, lastEviction, error, reclaim, refresh } =
    useVideoStorage(true, projectPath, fullHd);
  const others = useOtherPreviews(status !== null, projectPath, refresh);
  const helpId = useId();
  const fullHdHelpId = useId();
  const clearRef = useRef<HTMLButtonElement>(null);
  const clearedRef = useRef<HTMLParagraphElement>(null);
  const refreshRef = useRef<HTMLButtonElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  useRestoreButtonFocus(busy, clearRef, clearedRef);
  useRestoreButtonFocus(loading, retryRef, refreshRef);

  if (status === null && error === null) return null;

  const cleared = lastEviction ? (
    <p
      ref={clearedRef}
      className="settings-sheet-help"
      role="status"
      tabIndex={-1}
    >
      {evictionNotice(
        lastEviction.bytes_freed +
          nonNeg(lastEviction.export_pieces_bytes_freed),
      )}
    </p>
  ) : null;
  // The project has no cameras, and nothing that they left can go, or it was just cleared.
  if (status !== null && !status.visible) {
    const showOthers =
      nonNeg(others.previews?.freeable_bytes) > 0 || others.cleared !== null;
    return cleared || showOthers ? (
      <section
        className="settings-sheet-section settings-sheet-video-storage"
        aria-label={SECTION_LABEL}
      >
        <h3 className="settings-sheet-label">{SECTION_LABEL}</h3>
        {cleared}
        {showOthers ? (
          <>
            <dl className="settings-sheet-storage-list">
              <OtherEpisodePreviewsRow model={others} />
            </dl>
            <OtherEpisodePreviews model={others} />
          </>
        ) : null}
      </section>
    ) : null;
  }

  const changeFullHd = (on: boolean) => {
    setFullHdPreviews(on);
    if (on) return;
    // If the host can't be reached, it finishes them, and they count as unused.
    cancelVideoPrepare(projectPath, undefined, { onlyFullHd: true }).catch(
      () => undefined,
    );
  };
  const leftoverFullHd = fullHd ? 0 : nonNeg(status?.proxies_1080p_bytes);

  const usedBytes = status ? nonNeg(status.total_used_bytes) : 0;
  // The limit is one for the previews of all episodes.
  const allBytes = usedBytes + nonNeg(others.previews?.counted_bytes);
  const exportPartBytes = nonNeg(status?.export_pieces_bytes);
  const reclaimableBytes =
    nonNeg(status?.reclaimable_bytes) +
    (status?.export_pieces_in_use ? 0 : exportPartBytes);
  const pinnedBytes = status ? nonNeg(status.pinned_bytes) : 0;
  const rawTotal = status ? nonNeg(status.volume_total_bytes) : 0;
  const rawFree = status ? nonNeg(status.volume_free_bytes) : 0;
  const volumeTotalBytes = Math.max(rawTotal, rawFree);
  const volumeFreeBytes = Math.min(rawFree, volumeTotalBytes);

  const computedBudget = status
    ? computeVideoCacheBudget({
        volumeTotalBytes,
        volumeFreeBytes,
        cacheUsedBytes: allBytes,
      })
    : null;

  const explicitBudget = status ? nonNeg(status.budget_bytes) : 0;
  const effectiveBudgetBytes =
    explicitBudget > 0
      ? explicitBudget
      : (computedBudget?.effectiveBudgetBytes ?? 0);

  let budgetStatus: VideoStorageStatus = "ok";
  if (computedBudget?.status === "disk_critical") {
    budgetStatus = "disk_critical";
  } else if (
    status?.over_budget === true ||
    (effectiveBudgetBytes > 0 && allBytes > effectiveBudgetBytes)
  ) {
    budgetStatus = "over_cap";
  } else if (
    computedBudget?.status === "approaching_cap" ||
    (effectiveBudgetBytes > 0 &&
      allBytes / effectiveBudgetBytes >= APPROACHING_CAP_RATIO)
  ) {
    budgetStatus = "approaching_cap";
  }

  const usagePct =
    effectiveBudgetBytes > 0
      ? Math.min(100, Math.round((allBytes / effectiveBudgetBytes) * 100))
      : allBytes > 0
        ? 100
        : 0;

  const badge = budgetBadge(budgetStatus);
  const usageText =
    effectiveBudgetBytes > 0
      ? `${formatStorageBytes(allBytes)} of ${formatStorageBytes(effectiveBudgetBytes)}`
      : formatStorageBytes(allBytes);

  const location = status?.redirected_for_cloud_sync
    ? describeVideoCacheLocation({
        redirected: true,
        projectInCloudSync: true,
        cloudProvider: normalizeCloudSyncProvider(status.cloud_sync_provider),
        cacheDisplayPath: "Local cache",
      })
    : null;

  const otherBytes = status ? nonNeg(status.other_bytes) : 0;
  const breakdownRows = status
    ? [
        { label: "This episode", bytes: usedBytes },
        {
          label: "Previews (540p)",
          bytes: nonNeg(status.proxies_540p_bytes),
        },
        { label: "Previews (360p)", bytes: nonNeg(status.proxies_360p_bytes) },
        {
          label: "Previews (1080p)",
          bytes: nonNeg(status.proxies_1080p_bytes),
        },
        { label: "Filmstrip pictures", bytes: nonNeg(status.sprites_bytes) },
        { label: "Still pictures", bytes: nonNeg(status.stills_bytes) },
        ...(otherBytes > 0
          ? [{ label: "Other files", bytes: otherBytes }]
          : []),
        ...(exportPartBytes > 0
          ? [{ label: "Export parts", bytes: exportPartBytes }]
          : []),
        { label: "In use", bytes: pinnedBytes },
        { label: "Can be cleared", bytes: reclaimableBytes },
      ]
    : [];

  const clearDisabledReason = busy
    ? BUSY_REASON
    : loading
      ? REFRESHING_REASON
      : reclaimableBytes === 0
        ? exportPartBytes > 0
          ? EXPORT_USES_PARTS_REASON
          : NOTHING_TO_CLEAR_REASON
        : undefined;
  const refreshDisabledReason = busy
    ? BUSY_REASON
    : loading
      ? REFRESHING_REASON
      : undefined;

  return (
    <section
      className="settings-sheet-section settings-sheet-video-storage"
      aria-label={SECTION_LABEL}
      aria-busy={busy || loading || undefined}
    >
      <h3 className="settings-sheet-label">{SECTION_LABEL}</h3>
      {status ? (
        <>
          <div className="settings-sheet-storage-summary">
            <span>{usageText}</span>
            <Pill tone={badge.tone}>{badge.label}</Pill>
          </div>
          <span
            className="settings-sheet-storage-bar"
            data-status={budgetStatus}
            role="progressbar"
            aria-label="Video cache usage"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={usagePct}
            aria-valuetext={usageText}
          >
            <span
              className="settings-sheet-storage-fill"
              style={{ inlineSize: `${usagePct}%` }}
            />
          </span>
          {location ? (
            <p className="settings-sheet-help">
              <strong>{location.title}.</strong> {location.explanation}
            </p>
          ) : null}
          <dl className="settings-sheet-storage-list">
            {breakdownRows.map((row) => (
              <div key={row.label} className="settings-sheet-storage-row">
                <dt>{row.label}</dt>
                <dd>{formatStorageBytes(row.bytes)}</dd>
              </div>
            ))}
            <OtherEpisodePreviewsRow model={others} />
          </dl>
          <label className="settings-sheet-switch">
            <span>{FULL_HD_LABEL}</span>
            <input
              type="checkbox"
              role="switch"
              className="sys-adv-switch"
              checked={fullHd}
              aria-checked={fullHd}
              aria-describedby={fullHdHelpId}
              onChange={(event) => changeFullHd(event.target.checked)}
            />
          </label>
          <p id={fullHdHelpId} className="settings-sheet-help">
            {FULL_HD_HELP}
            {leftoverFullHd > 0 ? ` ${FULL_HD_LEFTOVER}` : null}
          </p>
          <div className="settings-sheet-actions">
            <Button
              ref={clearRef}
              disabledReason={clearDisabledReason}
              aria-busy={busy || undefined}
              aria-describedby={helpId}
              onClick={() => void reclaim()}
            >
              {busy ? "Clearing unused cache…" : "Clear unused cache"}
            </Button>
            <Button
              ref={refreshRef}
              disabledReason={refreshDisabledReason}
              aria-busy={loading || undefined}
              onClick={() => {
                others.countAgain();
                void refresh();
              }}
            >
              Refresh
            </Button>
          </div>
          <p id={helpId} className="settings-sheet-help">
            {SAFE_CACHE_NOTE}
            {exportPartBytes > 0 ? ` ${EXPORT_PARTS_NOTE}` : null}
          </p>
          {cleared}
          <OtherEpisodePreviews model={others} />
        </>
      ) : null}
      <InlineError message={error} />
      {status === null && error !== null ? (
        <div className="settings-sheet-actions">
          <Button
            ref={retryRef}
            disabledReason={loading ? REFRESHING_REASON : undefined}
            aria-busy={loading || undefined}
            onClick={() => void refresh()}
          >
            Retry
          </Button>
        </div>
      ) : null}
    </section>
  );
}

/**
 * Settings → Video cache: host-only video preview storage breakdown and cleanup.
 * Renders nothing for guests, on Home or when video is off. An audio-only episode shows only the
 * previews of other episodes, while some can be cleared.
 */
export function VideoStorageSection() {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoStoragePanel projectPath={hostPath} />
  ) : null;
}
