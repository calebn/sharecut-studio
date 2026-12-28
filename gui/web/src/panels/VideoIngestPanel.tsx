import {
  type ComponentProps,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import type { VideoStorageMode } from "../api";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useAfter } from "../hooks/useAfter";
import { useKeepPanelKeyboard } from "../hooks/useKeepPanelKeyboard";
import { focusWasDropped } from "../hooks/useRestoreButtonFocus";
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
import { isOff } from "../utils/isOff";
import { cameraFileName, cameraName, fileOfCamera } from "../video/cameraNames";
import { useRunningVideoJob } from "../video/useRunningVideoJob";
import {
  extractDialogueTrackOptions,
  resolveTrackDisplayName,
  type VideoIngestTrackOption,
} from "../video/videoIngestTracks";
import { savedCameraCrops } from "../video/videoReframeMath";
import { CameraFollowsField } from "./CameraFollowsField";
import { CameraNameField } from "./CameraNameField";
import { CameraWideToggle } from "./CameraWideToggle";
import { ImportFollowsRow } from "./ImportFollowsRow";
import { PickPathsButton } from "./PickPathsButton";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoCollectMedia } from "./VideoCollectMedia";
import { VideoImportPlan } from "./VideoImportPlan";
import {
  addPaths,
  buildCandidateGroups,
  canBeNewPerson,
  everyoneLine,
  filesInShow,
  folderCameras,
  framingBadgeLabel,
  mediaSummary,
  rotationBadgeLabel,
  scanSummary,
  syncSummaryLabel,
  vendorBadgeLabel,
} from "./videoIngestLabels";

const SECTION_LABEL = "Video cameras";
const REFRESH_BUSY_REASON = "Refreshing cameras.";
/** Copying clones where the disk can, which takes no time and no space, and copies elsewhere. */
const STORAGE_OPTIONS: readonly {
  readonly id: VideoStorageMode;
  readonly label: string;
}[] = [
  { id: "auto", label: "Automatic" },
  { id: "reference", label: "Where they are" },
  { id: "clone", label: "Copy into the project" },
];

export type VideoIngestPanelProps = {
  readonly onOpenReframe?: (cameraId: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
};

/** An import or a check of a small file is over at once, and a row that comes and goes only flickers. */
const QUICK_JOB_MS = 500;

function VideoFilesJobRow(props: ComponentProps<typeof JobProgressRow>) {
  const quick = props.job?.kind !== "video_sync";
  const late = useAfter(quick ? QUICK_JOB_MS : null);
  return quick && !late ? null : <JobProgressRow {...props} />;
}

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
  const relinkJob = useRunningVideoJob("video_relink", projectPath, reload);
  const job = importJob ?? syncJob ?? relinkJob;
  const [cancelFailed, setCancelFailed] = useState<{
    readonly jobId: string;
    readonly message: string;
  } | null>(null);
  // The row of the import that runs stands for its card. The job is over a moment before this
  // panel knows what came of it, and the card would come back for that moment.
  const [importRan, setImportRan] = useState(false);
  const importing = importJob !== null || (importRan && ingest.busy);
  if (importing !== importRan) setImportRan(importing);
  const plan = importing ? null : ingest.importPlan;
  const model = collecting || job !== null ? { ...ingest, busy: true } : ingest;
  const folderPathId = useId();
  const searchRootsId = useId();
  const sourcePathsId = useId();
  const labelInputId = useId();
  const offsetInputId = useId();
  const lipInputId = useId();

  const program = useDaw((s) => s.project?.video);

  const hasCameras = model.cameras.length > 0;
  const people = model.folderDiscovery?.people ?? [];
  const hasVideoCandidates = people.some(
    (person) => person.chapter_groups.length > 0,
  );
  const everyone = folderCameras(people, model.cameras, trackOptions);
  const vendor =
    model.folderDiscovery && vendorBadgeLabel(model.folderDiscovery.vendor);
  const inShow = filesInShow(model.cameras);
  const addTo = model.cameras.find(
    (camera) => camera.camera_id === model.importDraft.cameraId,
  );
  const newPerson = !addTo && model.importDraft.newPerson;
  const hasSearchRoots = model.searchRootsText.trim().length > 0;
  const missing = model.cameras
    .flatMap((camera) => camera.media)
    .filter((media) => media.file_state === "missing").length;
  const scanDisabledReason = model.busy
    ? BUSY_REASON
    : !model.folderPathText.trim()
      ? "Enter or choose a folder to scan."
      : undefined;
  const importDisabledReason = model.busy
    ? BUSY_REASON
    : !model.importDraft.sourcePathsText.trim()
      ? "Choose at least one camera file."
      : undefined;

  const panel = useRef<HTMLElement>(null);
  // The import card closed with the keyboard on it: hand it back to the form.
  const importButton = useRef<HTMLButtonElement>(null);
  const sourcePathsBox = useRef<HTMLTextAreaElement>(null);
  const returnKeyboard = useRef(false);
  const planOpen = model.importPlan !== null;
  useEffect(() => {
    if (planOpen || !returnKeyboard.current) return;
    returnKeyboard.current = false;
    // An import can take minutes, and the person can have gone on elsewhere.
    if (!focusWasDropped() && document.activeElement !== panel.current) return;
    const button = importButton.current;
    (button && !isOff(button) ? button : sourcePathsBox.current)?.focus({
      preventScroll: true,
    });
  }, [planOpen]);

  useKeepPanelKeyboard(model.busy || model.loading, panel);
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
        <VideoFilesJobRow
          key={job.id}
          title={
            importJob
              ? "Adding camera files"
              : syncJob
                ? "Finding where the cameras fit"
                : "Checking camera files"
          }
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
              <span>Folders to search for moved files (one per line)</span>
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
          {missing > 1 ? (
            <div className="video-ingest-row">
              <span className="video-ingest-meta">
                {`${missing} camera files aren't where they were.`}
              </span>
              <Button
                disabledReason={
                  model.busy
                    ? BUSY_REASON
                    : !hasSearchRoots
                      ? "Choose the folder or drive that has the files."
                      : undefined
                }
                onClick={() => void model.findMissing()}
              >
                Find all missing files
              </Button>
            </div>
          ) : null}
          <ul className="video-ingest-list">
            {model.cameras.map((cam) => {
              const title = cameraName(cam, model.cameras);
              const framingBadge = framingBadgeLabel(
                savedCameraCrops(program, cam.camera_id),
              );
              return (
                <li key={cam.camera_id} className="video-ingest-card">
                  <div className="video-ingest-row">
                    <CameraNameField
                      cameraId={cam.camera_id}
                      name={title}
                      label={cam.label}
                    />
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
                      onClick={() => void model.removeCamera(cam.camera_id)}
                    >
                      Remove
                    </Button>
                  </div>
                  {cam.media.map((media) => {
                    const file = cameraFileName(cam, media);
                    const whose = fileOfCamera(cam, media, model.cameras);
                    const rotationBadge = rotationBadgeLabel(media);
                    return (
                      <div key={media.media_id} className="video-ingest-row">
                        <span className="video-ingest-meta">
                          {mediaSummary(media)}
                        </span>
                        {media.file_state === "missing" ? (
                          <Pill tone="warning">Can't find this file</Pill>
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
                            aria-label={`Sync ${whose}`}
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
                            {`Sync ${file}`}
                          </Button>
                        ) : null}
                        {media.file_state === "changed" ? (
                          <Button
                            aria-label={`Use changed file ${whose}`}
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
                          data-next
                          aria-label={`Find ${whose}`}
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
                          {`Find ${file}`}
                        </Button>
                        {cam.media.length > 1 ? (
                          <Button
                            aria-label={`Remove ${file} from ${title}`}
                            disabledReason={
                              model.busy ? BUSY_REASON : undefined
                            }
                            onClick={() =>
                              void model.removeCamera(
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
            onWorkingChange={(working) => {
              if (working) ingest.dropResult();
              setCollectingPath((current) =>
                working
                  ? projectPath
                  : current === projectPath
                    ? null
                    : current,
              );
            }}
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
        aria-label="Scan a recording folder"
      >
        <div className="video-ingest-row">
          <label className="video-ingest-field" htmlFor={folderPathId}>
            <span>Recording folder</span>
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
              {vendor ? <Pill tone="ok">{vendor}</Pill> : null}
              <span className="video-ingest-meta">
                {scanSummary(model.folderDiscovery)}
              </span>
            </div>
            {!hasVideoCandidates ? (
              <p className="video-ingest-empty">
                No camera files in this folder.
              </p>
            ) : (
              <>
                {everyone.length > 1 && model.importPlanPeople.length === 0 ? (
                  <div className="video-ingest-row">
                    <span className="video-ingest-meta">
                      {everyoneLine(everyone)}
                    </span>
                    <Button
                      variant="primary"
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => void model.checkImport(everyone)}
                    >
                      {everyone.every((person) => !person.followsTrackId)
                        ? `Add ${everyone.length} people`
                        : `Import ${everyone.length} cameras`}
                    </Button>
                  </div>
                ) : null}
                <ul className="video-ingest-list">
                  {people.map((person, personIdx) => {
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
                          ) : candidateGroups.length > 0 &&
                            person.new_person_refusal ? (
                            <span className="video-ingest-meta">
                              {person.new_person_refusal}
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
                                      newPerson: canBeNewPerson(person),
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
              <span>
                {newPerson ? "Their name" : "Camera label"} (optional)
              </span>
              <input
                id={labelInputId}
                className="video-ingest-input"
                type="text"
                placeholder={newPerson ? "From the file name" : undefined}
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

        {addTo ? null : (
          <ImportFollowsRow
            draft={model.importDraft}
            trackOptions={trackOptions}
            onFollow={model.setFollowsTrackId}
            onNewPerson={model.setNewPerson}
          />
        )}

        <div className="video-ingest-row">
          <SegmentedControl label="Keep files">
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
          {newPerson ? null : (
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
          )}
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
          {plan ? null : (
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
        {plan ? (
          <VideoImportPlan
            plan={plan}
            people={model.importPlanPeople}
            camera={addTo && cameraName(addTo, model.cameras)}
            busy={model.busy}
            blocked={
              model.importPlanPeople.length > 0
                ? undefined
                : importDisabledReason
            }
            onImport={() => void model.importCamera()}
            onCancel={model.dropImportPlan}
            onHold={(held) => {
              returnKeyboard.current = held;
            }}
          />
        ) : null}
      </div>

      {/* Each line is spoken as it comes, not again with the next one. */}
      <div role="status" aria-atomic="false">
        {model.result.map((line) => (
          <p key={line} className="video-ingest-meta">
            {line}
          </p>
        ))}
      </div>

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
 * Host-only Video Cameras panel (Import, Find & Sync): renders nothing when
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
