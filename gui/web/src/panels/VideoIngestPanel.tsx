import { useEffect, useId, useMemo, useRef, useState } from "react";
import type {
  VideoCameraMediaResponse,
  VideoFolderDiscoveryResponse,
  VideoFolderPersonResponse,
  VideoStorageMode,
} from "../api";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useVideoIngest, type VideoIngestModel } from "../hooks/useVideoIngest";
import { useDaw } from "../state/useDaw";
import type { ProgramFramingView } from "../types/project.generated";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { useRunningVideoJob } from "../video/useRunningVideoJob";
import {
  extractDialogueTrackOptions,
  resolveTrackDisplayName,
  type VideoIngestTrackOption,
} from "../video/videoIngestTracks";
import { savedCameraFraming } from "../video/videoReframeMath";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoCollectMedia } from "./VideoCollectMedia";
import { VideoImportPlan } from "./VideoImportPlan";

const SECTION_LABEL = "Video cameras";
const REFRESH_BUSY_REASON = "Refreshing cameras.";
const STORAGE_OPTIONS: readonly {
  readonly id: VideoStorageMode;
  readonly label: string;
}[] = [
  { id: "auto", label: "Auto" },
  { id: "reference", label: "Reference" },
  { id: "clone", label: "Clone" },
  { id: "copy", label: "Copy" },
];

function mediaSummary(media: VideoCameraMediaResponse): string {
  const parts = [media.display_path];
  const rotated = media.rotation === 90 || media.rotation === 270;
  const dispW =
    media.display_width && media.display_width > 0
      ? media.display_width
      : rotated
        ? media.height
        : media.width;
  const dispH =
    media.display_height && media.display_height > 0
      ? media.display_height
      : rotated
        ? media.width
        : media.height;
  if (dispW && dispH) {
    parts.push(`${dispW}x${dispH}`);
  }
  if (media.codec) {
    parts.push(media.codec);
  }
  if (media.storage_mode) {
    parts.push(media.storage_mode);
  }
  return parts.join(" · ");
}

const SYNC_METHOD_LABELS: Readonly<Record<string, string>> = {
  ledger: "from the recording",
  audio: "by sound",
  clap: "by a clap",
  timecode: "by timecode",
  manual: "by hand",
};

function syncSummaryLabel(media: VideoCameraMediaResponse): string {
  const used = media.sync.find((row) => row.synced);
  if (!media.synced || !used) return "Needs sync";
  return ["Synced", SYNC_METHOD_LABELS[used.method]].filter(Boolean).join(" ");
}

function framingBadgeLabel(framing: ProgramFramingView | null): string | null {
  if (!framing) return null;
  return framing.zoom > 1.005
    ? `${framing.aspect} · ${framing.zoom.toFixed(2)}x`
    : framing.aspect;
}

function rotationBadgeLabel(media: VideoCameraMediaResponse): string | null {
  if (
    media.rotation === 90 ||
    media.rotation === 180 ||
    media.rotation === 270
  ) {
    return `Rotated ${String(media.rotation)}°`;
  }
  return null;
}

const VENDOR_LABELS: Readonly<
  Record<VideoFolderDiscoveryResponse["vendor"], string>
> = {
  riverside: "Riverside",
  zoom: "Zoom",
  squadcast: "SquadCast",
  zencastr: "Zencastr",
  unknown: "Generic",
};

function vendorBadgeLabel(
  vendor: VideoFolderDiscoveryResponse["vendor"],
): string {
  return VENDOR_LABELS[vendor] ?? "Generic";
}

function buildCandidateGroups(person: VideoFolderPersonResponse) {
  if (person.chapter_groups.length > 0) {
    return person.chapter_groups.map((g, idx) => ({
      key: `${g.group_key}:${g.file_relpaths.join("|")}:${idx}`,
      label: `${g.camera_family}: ${g.file_relpaths.join(", ")}`,
      paths: g.file_relpaths,
      actionLabel: `Use ${person.speaker_label} group ${idx + 1} for import`,
    }));
  }
  if (person.video_relpaths.length > 0) {
    return [
      {
        key: `video:${person.speaker_label}`,
        label: `video: ${person.video_relpaths.join(", ")}`,
        paths: person.video_relpaths,
        actionLabel: `Use ${person.speaker_label} for import`,
      },
    ];
  }
  return [];
}

export type VideoIngestPanelProps = {
  readonly onOpenReframe?: (cameraId: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
  readonly trackOptions?: readonly VideoIngestTrackOption[];
};

export function VideoIngestPanelView({
  model: ingest,
  onOpenReframe,
  onOpenMonitor,
  trackOptions,
  projectPath,
}: {
  readonly model: VideoIngestModel;
  /** The open project; Collect media is shown only when it is known. */
  readonly projectPath?: string;
} & VideoIngestPanelProps) {
  // While Collect media copies, every other camera action waits as for any action.
  // The flag names the project it was set for, so a switch mid-copy never leaves the
  // next project's panel busy.
  const [collectingPath, setCollectingPath] = useState<string | null>(null);
  const collecting =
    projectPath !== undefined && collectingPath === projectPath;
  const syncJob = useRunningVideoJob(
    "video_sync",
    projectPath,
    () => void ingest.reload(),
  );
  const [cancelFailed, setCancelFailed] = useState<{
    readonly jobId: string;
    readonly message: string;
  } | null>(null);
  const model =
    collecting || syncJob !== null ? { ...ingest, busy: true } : ingest;
  const folderPathId = useId();
  const searchRootsId = useId();
  const sourcePathsId = useId();
  const trackInputId = useId();
  const labelInputId = useId();
  const offsetInputId = useId();
  const lipInputId = useId();

  const program = useDaw((s) => s.project?.video);

  const hasCameras = model.cameras.length > 0;
  const hasVideoCandidates =
    model.folderDiscovery?.people.some(
      (person) => buildCandidateGroups(person).length > 0,
    ) ?? false;
  const hasSearchRoots = model.searchRootsText.trim().length > 0;
  const scanDisabledReason = model.busy
    ? BUSY_REASON
    : !model.folderPathText.trim()
      ? "Enter a workspace folder to scan."
      : undefined;
  const importDisabledReason = model.busy
    ? BUSY_REASON
    : !model.importDraft.sourcePathsText.trim()
      ? "Enter at least one camera file."
      : !model.importDraft.followsTrackId.trim()
        ? "Enter the track ID this camera follows."
        : undefined;

  // The import card closed with the keyboard on it: hand it back to the form.
  const importButton = useRef<HTMLButtonElement>(null);
  const sourcePathsBox = useRef<HTMLTextAreaElement>(null);
  const returnKeyboard = useRef(false);
  const planShown = model.importPlan !== null;
  useEffect(() => {
    if (planShown || !returnKeyboard.current) return;
    returnKeyboard.current = false;
    const button = importButton.current;
    (button && !button.disabled ? button : sourcePathsBox.current)?.focus({
      preventScroll: true,
    });
  }, [planShown]);

  return (
    <section
      className="video-ingest-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="video-ingest-header">
        <h3 className="video-ingest-title">{SECTION_LABEL}</h3>
        <div className="video-ingest-row">
          <Button
            disabledReason={
              model.busy
                ? BUSY_REASON
                : model.loading
                  ? REFRESH_BUSY_REASON
                  : undefined
            }
            aria-busy={model.loading || undefined}
            onClick={() => void model.refresh()}
          >
            Refresh cameras
          </Button>
          <Button
            disabledReason={
              model.busy
                ? BUSY_REASON
                : !hasCameras
                  ? "Import a camera first."
                  : undefined
            }
            onClick={() => void model.syncCameras(null)}
          >
            Sync all cameras
          </Button>
        </div>
      </div>

      {syncJob ? (
        <JobProgressRow
          title="Finding where the cameras fit"
          job={syncJob}
          cancellingCopy="Cancelling…"
          onCancelFailed={(message) =>
            setCancelFailed({ jobId: syncJob.id, message })
          }
        />
      ) : null}

      {hasCameras ? (
        <>
          <div className="video-ingest-row">
            <label className="video-ingest-field" htmlFor={searchRootsId}>
              <span>Relink search folders</span>
              <input
                id={searchRootsId}
                className="video-ingest-input"
                type="text"
                value={model.searchRootsText}
                onChange={(event) =>
                  model.setSearchRootsText(event.target.value)
                }
              />
            </label>
          </div>
          <ul className="video-ingest-list">
            {model.cameras.map((cam) => {
              const title = cam.label.trim() || cam.camera_id;
              const framingBadge = framingBadgeLabel(
                savedCameraFraming(program, cam.camera_id),
              );
              return (
                <li key={cam.camera_id} className="video-ingest-card">
                  <div className="video-ingest-row">
                    <strong>{title}</strong>
                    <span className="video-ingest-meta">
                      {`Follows ${resolveTrackDisplayName(cam.follows_track_id, trackOptions)}`}
                    </span>
                    {framingBadge ? (
                      <Pill tone="neutral">{framingBadge}</Pill>
                    ) : null}
                    <Button
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => void model.syncCameras(cam.camera_id)}
                    >
                      {`Sync ${title}`}
                    </Button>
                    {onOpenMonitor ? (
                      <Button
                        aria-label={`Open ${title} in Monitor`}
                        onClick={() => onOpenMonitor(cam.camera_id)}
                      >
                        Monitor
                      </Button>
                    ) : null}
                    {onOpenReframe ? (
                      <Button
                        aria-label={`Reframe ${title}`}
                        onClick={() => onOpenReframe(cam.camera_id)}
                      >
                        Reframe
                      </Button>
                    ) : null}
                  </div>
                  {cam.media.map((media) => {
                    const rotationBadge = rotationBadgeLabel(media);
                    return (
                      <div key={media.media_id} className="video-ingest-row">
                        <span className="video-ingest-meta">
                          {mediaSummary(media)}
                        </span>
                        {media.file_state === "missing" ? (
                          <Pill tone="warning">Offline: relink to use</Pill>
                        ) : media.file_state === "released" ? (
                          <Pill tone="neutral">In your bucket</Pill>
                        ) : null}
                        <Pill tone={media.synced ? "ok" : "warning"}>
                          {syncSummaryLabel(media)}
                        </Pill>
                        {rotationBadge ? (
                          <Pill tone="neutral">{rotationBadge}</Pill>
                        ) : null}
                        {cam.media.length > 1 ? (
                          <Button
                            disabledReason={
                              model.busy ? BUSY_REASON : undefined
                            }
                            onClick={() =>
                              void model.syncCameras(
                                cam.camera_id,
                                media.media_id,
                              )
                            }
                          >
                            {`Sync ${media.label?.trim() || media.media_id}`}
                          </Button>
                        ) : null}
                        <Button
                          disabledReason={
                            model.busy
                              ? BUSY_REASON
                              : !hasSearchRoots
                                ? "Enter search folders to relink."
                                : undefined
                          }
                          onClick={() =>
                            void model.relinkMedia(
                              cam.camera_id,
                              media.media_id,
                            )
                          }
                        >
                          {`Relink ${media.media_id}`}
                        </Button>
                      </div>
                    );
                  })}
                </li>
              );
            })}
          </ul>
          {projectPath ? (
            <VideoCollectMedia
              key={projectPath}
              projectPath={projectPath}
              cameras={model.cameras}
              busy={ingest.busy || syncJob !== null}
              onWorkingChange={(working) =>
                setCollectingPath((current) =>
                  working
                    ? projectPath
                    : current === projectPath
                      ? null
                      : current,
                )
              }
              onCollected={ingest.reload}
            />
          ) : null}
        </>
      ) : model.loading && !model.error ? (
        <p className="video-ingest-meta" role="status">
          Checking cameras…
        </p>
      ) : (
        <p className="video-ingest-empty">No cameras imported yet.</p>
      )}

      <div
        className="video-ingest-form"
        role="group"
        aria-label="Discover vendor folder"
      >
        <div className="video-ingest-row">
          <label className="video-ingest-field" htmlFor={folderPathId}>
            <span>Vendor folder</span>
            <input
              id={folderPathId}
              className="video-ingest-input"
              type="text"
              value={model.folderPathText}
              onChange={(event) => model.setFolderPathText(event.target.value)}
            />
          </label>
          <Button
            disabledReason={scanDisabledReason}
            onClick={() => void model.discoverFolder()}
          >
            Scan folder
          </Button>
        </div>

        {model.folderDiscovery ? (
          <div className="video-ingest-card">
            <div className="video-ingest-row" role="status">
              <Pill tone="ok">
                {vendorBadgeLabel(model.folderDiscovery.vendor)}
              </Pill>
              <span className="video-ingest-meta">
                {`Scanned ${model.folderDiscovery.scanned_files} files (${model.folderDiscovery.people.length} speakers).`}
              </span>
              {model.folderDiscovery.truncated ? (
                <Pill tone="warning">Truncated</Pill>
              ) : null}
              {model.folderDiscovery.unmatched_relpaths.length > 0 ? (
                <span className="video-ingest-meta">
                  {`${model.folderDiscovery.unmatched_relpaths.length} unmatched`}
                </span>
              ) : null}
            </div>
            {!hasVideoCandidates ? (
              <p className="video-ingest-empty">
                No camera candidates found in this folder.
              </p>
            ) : (
              <ul className="video-ingest-list">
                {model.folderDiscovery.people.map((person, personIdx) => {
                  const candidateGroups = buildCandidateGroups(person);
                  return (
                    <li
                      key={`${person.speaker_label}:${personIdx}`}
                      className="video-ingest-card"
                    >
                      <div className="video-ingest-row">
                        <strong>{person.speaker_label}</strong>
                        {person.suggested_track_id ? (
                          <span className="video-ingest-meta">
                            {`Suggested track: ${resolveTrackDisplayName(person.suggested_track_id, trackOptions)}`}
                          </span>
                        ) : null}
                      </div>
                      {candidateGroups.length === 0 ? (
                        <span className="video-ingest-meta">
                          Audio only — no video files.
                        </span>
                      ) : (
                        candidateGroups.map((group) => (
                          <div key={group.key} className="video-ingest-row">
                            <span className="video-ingest-meta">
                              {group.label}
                            </span>
                            <Button
                              aria-label={group.actionLabel}
                              onClick={() =>
                                model.applyDiscoveredCandidate({
                                  sourcePaths: group.paths,
                                  label: person.speaker_label,
                                  suggestedTrackId:
                                    person.suggested_track_id ?? null,
                                })
                              }
                            >
                              Use for import
                            </Button>
                          </div>
                        ))
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        ) : null}
      </div>

      <div
        className="video-ingest-form"
        role="group"
        aria-label="Import camera"
      >
        <div className="video-ingest-row">
          <label className="video-ingest-field" htmlFor={sourcePathsId}>
            <span>Camera files (one per line)</span>
            <textarea
              ref={sourcePathsBox}
              id={sourcePathsId}
              className="video-ingest-input"
              rows={2}
              value={model.importDraft.sourcePathsText}
              onChange={(event) => model.setSourcePathsText(event.target.value)}
            />
          </label>
          <label className="video-ingest-field" htmlFor={trackInputId}>
            <span>Follows track ID</span>
            <input
              id={trackInputId}
              className="video-ingest-input"
              type="text"
              value={model.importDraft.followsTrackId}
              onChange={(event) => model.setFollowsTrackId(event.target.value)}
            />
          </label>
          <label className="video-ingest-field" htmlFor={labelInputId}>
            <span>Camera label (optional)</span>
            <input
              id={labelInputId}
              className="video-ingest-input"
              type="text"
              value={model.importDraft.label}
              onChange={(event) => model.setCameraLabel(event.target.value)}
            />
          </label>
        </div>

        {trackOptions && trackOptions.length > 0 ? (
          <div
            className="video-ingest-row"
            role="group"
            aria-label="Dialogue tracks"
          >
            {trackOptions.map((opt) => (
              <ToggleButton
                key={opt.id}
                quiet
                pressed={model.importDraft.followsTrackId === opt.id}
                onClick={() => model.setFollowsTrackId(opt.id)}
              >
                {opt.label}
              </ToggleButton>
            ))}
          </div>
        ) : null}

        <div className="video-ingest-row">
          <SegmentedControl label="Storage mode">
            {STORAGE_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                pressed={model.importDraft.storageMode === option.id}
                onClick={() => model.setStorageMode(option.id)}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <label className="video-ingest-field" htmlFor={offsetInputId}>
            <span>Manual offset (sec)</span>
            <input
              id={offsetInputId}
              className="video-ingest-input"
              type="text"
              placeholder="Found by sound"
              value={model.importDraft.manualOffsetText}
              onChange={(event) =>
                model.setManualOffsetText(event.target.value)
              }
            />
          </label>
          <label className="video-ingest-field" htmlFor={lipInputId}>
            <span>Lip-sync offset (ms)</span>
            <input
              id={lipInputId}
              className="video-ingest-input"
              type="text"
              value={model.importDraft.lipOffsetText}
              onChange={(event) => model.setLipOffsetText(event.target.value)}
            />
          </label>
          {model.importPlan ? null : (
            <Button
              ref={importButton}
              variant="primary"
              disabledReason={importDisabledReason}
              onClick={() => void model.checkImport()}
            >
              {model.busy ? "Working…" : "Import camera"}
            </Button>
          )}
        </div>
        {model.importPlan ? (
          <VideoImportPlan
            plan={model.importPlan}
            busy={model.busy}
            blocked={importDisabledReason}
            onImport={() => void model.importCamera()}
            onCancel={model.dropImportPlan}
            onHold={(held) => {
              returnKeyboard.current = held;
            }}
          />
        ) : null}
      </div>

      {model.lastImport ? (
        <p className="video-ingest-meta" role="status">
          {`Imported ${model.lastImport.label.trim() || model.lastImport.camera_id} (${model.lastImport.media.length} media).`}
        </p>
      ) : null}
      {model.lastRelink ? (
        <p className="video-ingest-meta" role="status">
          {`Relinked ${model.lastRelink.media_id} (${model.lastRelink.verified_by}).`}
        </p>
      ) : null}
      {model.lastSync ? (
        <p className="video-ingest-meta" role="status">
          {model.lastSync}
        </p>
      ) : null}

      <InlineError
        message={
          syncJob
            ? cancelFailed?.jobId === syncJob.id
              ? cancelFailed.message
              : null
            : model.error
        }
      />
    </section>
  );
}

function VideoIngestPanelHost({
  projectPath,
  onOpenReframe,
  onOpenMonitor,
}: {
  readonly projectPath: string;
  readonly onOpenReframe?: (cameraId: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
}) {
  const tracks = useDaw((s) => s.project?.tracks);
  const trackOptions = useMemo(
    () => extractDialogueTrackOptions(tracks),
    [tracks],
  );
  const trackIds = useMemo(
    () => trackOptions.map((opt) => opt.id),
    [trackOptions],
  );
  const model = useVideoIngest({
    enabled: true,
    projectPath,
    trackIds,
  });
  return (
    <VideoIngestPanelView
      model={model}
      projectPath={projectPath}
      trackOptions={trackOptions}
      onOpenReframe={onOpenReframe}
      onOpenMonitor={onOpenMonitor}
    />
  );
}

/**
 * Host-only Video Cameras panel (Import, Relink & Sync): renders nothing when
 * video is disabled, for guests, or on Home.
 */
export function VideoIngestPanel({
  onOpenReframe,
  onOpenMonitor,
}: VideoIngestPanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoIngestPanelHost
      projectPath={hostPath}
      onOpenReframe={onOpenReframe}
      onOpenMonitor={onOpenMonitor}
    />
  ) : null;
}
