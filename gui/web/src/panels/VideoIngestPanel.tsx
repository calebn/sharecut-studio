import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { VideoStorageMode } from "../api";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useVideoIngest } from "../hooks/useVideoIngest";
import type { VideoIngestModel } from "../hooks/videoIngestModel";
import { useDaw } from "../state/useDaw";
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
import { savedCameraCrops } from "../video/videoReframeMath";
import { CameraFollowsField } from "./CameraFollowsField";
import { CameraWideToggle } from "./CameraWideToggle";
import { PickPathsButton } from "./PickPathsButton";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoCollectMedia } from "./VideoCollectMedia";
import { VideoImportPlan } from "./VideoImportPlan";
import {
  addPaths,
  buildCandidateGroups,
  cameraName,
  filesInShow,
  folderCameras,
  framingBadgeLabel,
  mediaSummary,
  rotationBadgeLabel,
  syncSummaryLabel,
  vendorBadgeLabel,
} from "./videoIngestLabels";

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

export type VideoIngestPanelProps = {
  readonly onOpenReframe?: (cameraId: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
};

function VideoIngestPanelView({
  model: ingest,
  onOpenReframe,
  onOpenMonitor,
  trackOptions,
  projectPath,
}: {
  readonly model: VideoIngestModel;
  readonly trackOptions: readonly VideoIngestTrackOption[];
  readonly projectPath: string;
} & VideoIngestPanelProps) {
  // While Collect media copies, every other camera action waits as for any action.
  // The flag names the project it was set for, so a switch mid-copy never leaves the
  // next project's panel busy.
  const [collectingPath, setCollectingPath] = useState<string | null>(null);
  const collecting = collectingPath === projectPath;
  const reload = () => void ingest.reload();
  const syncJob = useRunningVideoJob("video_sync", projectPath, reload);
  const importJob = useRunningVideoJob("video_import", projectPath, reload);
  const job = importJob ?? syncJob;
  const [cancelFailed, setCancelFailed] = useState<{
    readonly jobId: string;
    readonly message: string;
  } | null>(null);
  const model = collecting || job !== null ? { ...ingest, busy: true } : ingest;
  const folderPathId = useId();
  const searchRootsId = useId();
  const sourcePathsId = useId();
  const labelInputId = useId();
  const offsetInputId = useId();
  const lipInputId = useId();

  const program = useDaw((s) => s.project?.video);

  const hasCameras = model.cameras.length > 0;
  const hasVideoCandidates =
    model.folderDiscovery?.people.some(
      (person) => person.chapter_groups.length > 0,
    ) ?? false;
  const everyone = folderCameras(
    model.folderDiscovery?.people ?? [],
    model.cameras,
    trackOptions,
  );
  const inShow = filesInShow(model.cameras);
  const addTo = model.cameras.find(
    (camera) => camera.camera_id === model.importDraft.cameraId,
  );
  const hasSearchRoots = model.searchRootsText.trim().length > 0;
  const scanDisabledReason = model.busy
    ? BUSY_REASON
    : !model.folderPathText.trim()
      ? "Enter or choose a folder to scan."
      : undefined;
  const importDisabledReason = model.busy
    ? BUSY_REASON
    : !model.importDraft.sourcePathsText.trim()
      ? "Choose at least one camera file."
      : !model.importDraft.cameraId && !model.importDraft.followsTrackId.trim()
        ? "Add the show's sound first. A camera follows one person's track."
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

  // The pressed button goes with what it removed: keep the keyboard in the panel.
  const panel = useRef<HTMLElement>(null);
  const removeButton = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (model.busy) return;
    const gone = removeButton.current?.isConnected === false;
    removeButton.current = null;
    if (gone && document.activeElement === document.body) {
      panel.current?.focus({ preventScroll: true });
    }
  }, [model.busy]);
  // Chosen while something else ran, which a scan has to wait for.
  const scanLater = useRef<{ projectPath: string; folder: string } | null>(
    null,
  );
  const { busy, discoverFolder } = model;
  useEffect(() => {
    if (busy) return;
    const later = scanLater.current;
    scanLater.current = null;
    if (later?.projectPath === projectPath) {
      void discoverFolder(later.folder);
    }
  }, [busy, discoverFolder, projectPath]);
  const remove = (
    button: HTMLButtonElement,
    cameraId: string,
    mediaId?: string,
  ) => {
    removeButton.current = button;
    void model.removeCamera(cameraId, mediaId);
  };

  return (
    <section
      ref={panel}
      tabIndex={-1}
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

      {job ? (
        <JobProgressRow
          title={importJob ? "Adding cameras" : "Finding where the cameras fit"}
          job={job}
          startingCopy="Starting…"
          cancellingCopy="Cancelling…"
          onCancelFailed={(message) =>
            setCancelFailed({ jobId: job.id, message })
          }
        />
      ) : null}

      {hasCameras ? (
        <>
          <div className="video-ingest-row">
            <label className="video-ingest-field" htmlFor={searchRootsId}>
              <span>Relink search folders (one per line)</span>
              <textarea
                id={searchRootsId}
                className="video-ingest-input"
                rows={1}
                value={model.searchRootsText}
                onChange={(event) =>
                  model.setSearchRootsText(event.target.value)
                }
              />
            </label>
            <PickPathsButton
              key={projectPath}
              what="folder"
              label="Choose search folder"
              busy={model.busy}
              onPicked={(paths) =>
                model.setSearchRootsText(addPaths(model.searchRootsText, paths))
              }
            />
          </div>
          <ul className="video-ingest-list">
            {model.cameras.map((cam) => {
              const title = cameraName(cam, model.cameras);
              const framingBadge = framingBadgeLabel(
                savedCameraCrops(program, cam.camera_id),
              );
              return (
                <li key={cam.camera_id} className="video-ingest-card">
                  <div className="video-ingest-row">
                    <strong>{title}</strong>
                    <CameraFollowsField
                      cameraId={cam.camera_id}
                      name={title}
                      followsTrackId={cam.follows_track_id}
                      trackOptions={trackOptions}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                    />
                    {framingBadge ? (
                      <Pill tone="neutral">{framingBadge}</Pill>
                    ) : null}
                    <Button
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => void model.syncCameras(cam.camera_id)}
                    >
                      {`Sync ${title}`}
                    </Button>
                    <CameraWideToggle
                      cameraId={cam.camera_id}
                      name={title}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                    />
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
                    <Button
                      aria-label={`Remove ${title}`}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={(event) =>
                        remove(event.currentTarget, cam.camera_id)
                      }
                    >
                      Remove
                    </Button>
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
                        ) : media.file_state === "changed" ? (
                          <Pill tone="warning">Changed on disk</Pill>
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
                        {media.file_state === "changed" ? (
                          <Button
                            aria-label={`Use the changed ${media.label?.trim() || media.media_id}`}
                            disabledReason={
                              model.busy ? BUSY_REASON : undefined
                            }
                            onClick={() =>
                              void model.relinkMedia(
                                cam.camera_id,
                                media.media_id,
                                true,
                              )
                            }
                          >
                            Use changed file
                          </Button>
                        ) : null}
                        <Button
                          disabledReason={
                            model.busy
                              ? BUSY_REASON
                              : !hasSearchRoots
                                ? "Choose the folder that has the file."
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
                        {cam.media.length > 1 ? (
                          <Button
                            aria-label={`Remove ${media.label?.trim() || media.media_id} from ${title}`}
                            disabledReason={
                              model.busy ? BUSY_REASON : undefined
                            }
                            onClick={(event) =>
                              remove(
                                event.currentTarget,
                                cam.camera_id,
                                media.media_id,
                              )
                            }
                          >
                            Remove
                          </Button>
                        ) : null}
                      </div>
                    );
                  })}
                </li>
              );
            })}
          </ul>
          <VideoCollectMedia
            key={projectPath}
            projectPath={projectPath}
            cameras={model.cameras}
            busy={ingest.busy || job !== null}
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
          <PickPathsButton
            key={projectPath}
            what="folder"
            label="Choose folder"
            scansNext
            busy={model.busy}
            onPicked={([folder = ""]) => {
              model.setFolderPathText(folder);
              if (model.busy) scanLater.current = { projectPath, folder };
              else void model.discoverFolder(folder);
            }}
          />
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
              {model.folderDiscovery.unmatched_paths.length > 0 ? (
                <span className="video-ingest-meta">
                  {`${model.folderDiscovery.unmatched_paths.length} unmatched`}
                </span>
              ) : null}
            </div>
            {!hasVideoCandidates ? (
              <p className="video-ingest-empty">
                No camera candidates found in this folder.
              </p>
            ) : (
              <>
                {everyone.length > 1 && model.importPlanPeople === 0 ? (
                  <div className="video-ingest-row">
                    <span className="video-ingest-meta">
                      {`${everyone.map((person) => person.label).join(", ")}: one camera each, following their own track.`}
                    </span>
                    <Button
                      variant="primary"
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => void model.checkImport(everyone)}
                    >
                      {`Import ${everyone.length} cameras`}
                    </Button>
                  </div>
                ) : null}
                <ul className="video-ingest-list">
                  {model.folderDiscovery.people.map((person, personIdx) => {
                    const candidateGroups = buildCandidateGroups(
                      person,
                      inShow,
                    );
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
                              {group.inShow ? (
                                <Pill tone="ok">In the show</Pill>
                              ) : (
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
                              )}
                            </div>
                          ))
                        )}
                      </li>
                    );
                  })}
                </ul>
              </>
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
          <PickPathsButton
            key={projectPath}
            what="files"
            label="Choose files"
            busy={model.busy}
            onPicked={(paths) =>
              model.setSourcePathsText(
                addPaths(model.importDraft.sourcePathsText, paths),
              )
            }
          />
          {addTo ? null : (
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
          )}
        </div>

        {hasCameras ? (
          <div
            className="video-ingest-row"
            role="group"
            aria-label="Which camera"
          >
            <ToggleButton
              quiet
              pressed={!addTo}
              onClick={() => model.setCameraId("")}
            >
              New camera
            </ToggleButton>
            {model.cameras.map((camera) => (
              <ToggleButton
                key={camera.camera_id}
                quiet
                pressed={camera === addTo}
                onClick={() => model.setCameraId(camera.camera_id)}
              >
                {`Add to ${cameraName(camera, model.cameras)}`}
              </ToggleButton>
            ))}
          </div>
        ) : null}

        {!addTo && trackOptions.length > 0 ? (
          <div className="video-ingest-row" role="group" aria-label="Follows">
            <span className="video-ingest-meta">Follows</span>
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
              {model.busy ? "Working…" : addTo ? "Add files" : "Import camera"}
            </Button>
          )}
        </div>
        {model.importPlan && !importJob ? (
          <VideoImportPlan
            plan={model.importPlan}
            people={model.importPlanPeople}
            camera={addTo && cameraName(addTo, model.cameras)}
            busy={model.busy}
            blocked={
              model.importPlanPeople > 0 ? undefined : importDisabledReason
            }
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
          {`Imported ${model.lastImport.media.length === 1 ? "1 file" : `${model.lastImport.media.length} files`} for ${model.lastImport.label.trim() || model.lastImport.camera_id}.`}
        </p>
      ) : null}
      {model.lastRelink ? (
        <p className="video-ingest-meta" role="status">
          {model.lastRelink.verified_by === "recording"
            ? "The show uses the changed file now. Its sync and shots stay. If the picture is off, press Sync."
            : `Relinked ${model.lastRelink.media_id} (${model.lastRelink.verified_by}).`}
        </p>
      ) : null}
      {model.lastSync ? (
        <p className="video-ingest-meta" role="status">
          {model.lastSync}
        </p>
      ) : null}

      <InlineError
        message={
          job
            ? cancelFailed?.jobId === job.id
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
