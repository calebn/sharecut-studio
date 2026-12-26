import { type ReactNode, useCallback, useMemo } from "react";
import { executePointerCommand } from "../commands/pointer";
import { seekTransport } from "../commands/seek";
import {
  useVideoProgram,
  type VideoProgramModel,
} from "../hooks/useVideoProgram";
import { ShotSections } from "../stage/edit/ShotSectionsView";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { spanLabels } from "../utils/time";
import { camerasFitting, camerasOutOfSync } from "../video/cameraSync";
import { ProgramAngleStrip } from "./ProgramAngleStrip";
import { ProgramPaceControl } from "./ProgramPaceControl";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const SECTION_LABEL = "Program director";
const ONE_CAMERA =
  "This show has one camera. Add a second one in Cameras, and ShareCut can switch between them as people talk.";

function runVideo(id: string, args: Record<string, unknown> = {}): void {
  void executePointerCommand(id, args);
}

export type VideoProgramPanelProps = {
  /** What to show for a show without cameras. */
  readonly emptyFallback?: ReactNode;
  readonly onOpenCameras?: () => void;
  readonly onOpenReframe?: (shotId: string, cameraId?: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
};

/** What keeps the show from switching between its cameras, and where to fix it. */
function CamerasNotice({
  cameras,
  onOpenCameras,
}: Pick<VideoProgramModel, "cameras"> &
  Pick<VideoProgramPanelProps, "onOpenCameras">) {
  const fitting = useDaw(camerasFitting);
  const unsynced = cameras.filter((cam) => !cam.synced).length;
  const text =
    unsynced > 0
      ? (fitting ?? camerasOutOfSync(unsynced))
      : cameras.length === 1
        ? ONE_CAMERA
        : null;
  if (text === null) return null;
  return (
    <div className="video-program-cameras-notice">
      <p className="video-program-status" role="status">
        {text}
      </p>
      {onOpenCameras ? (
        <Button onClick={onOpenCameras}>Open Cameras</Button>
      ) : null}
    </div>
  );
}

export function VideoProgramPanelView({
  model,
  emptyFallback,
  onOpenCameras,
  onOpenReframe,
  onOpenMonitor,
}: VideoProgramPanelProps & { readonly model: VideoProgramModel }) {
  const handlers = useMemo(
    () =>
      onOpenReframe
        ? {
            onReframe: (shot: { id: string; cam: string }) =>
              onOpenReframe(shot.id, shot.cam),
          }
        : undefined,
    [onOpenReframe],
  );
  const shotTimes = useMemo(() => spanLabels(model.shots), [model.shots]);
  if (!model.visible || model.cameras.length === 0) {
    if (model.error) {
      return (
        <section className="video-program-panel" aria-label={SECTION_LABEL}>
          <InlineError message={model.error} />
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }

  const activeShot = model.activeShot;

  return (
    <section className="video-program-panel" aria-label={SECTION_LABEL}>
      <div
        className="video-program-deck"
        role="group"
        aria-label="Program switching controls"
      >
        <div className="video-program-header">
          <div className="video-program-heading">
            <h3 className="video-program-title">{SECTION_LABEL}</h3>
          </div>

          <div className="video-program-toolbar">
            <SegmentedControl label="Director mode">
              {model.modeOptions.map((option) => (
                <ToggleButton
                  key={option.mode}
                  quiet
                  pressed={option.selected}
                  tip={option.description}
                  onClick={() => model.setProgramMode(option.mode)}
                >
                  {option.label}
                </ToggleButton>
              ))}
            </SegmentedControl>
            {model.toolbar.programMode === "auto" ? (
              <ProgramPaceControl />
            ) : null}

            {model.toolbar.livePinBanner ? (
              <div className="video-program-live-banner">
                <Pill tone="warning">{model.toolbar.livePinBanner}</Pill>
                <Button onClick={() => runVideo("video.endLivePin")}>
                  End pin
                </Button>
              </div>
            ) : null}

            {model.toolbar.previewBanner ? (
              <Pill tone="neutral">{model.toolbar.previewBanner}</Pill>
            ) : null}
          </div>
        </div>

        <ProgramAngleStrip model={model} />
      </div>

      <CamerasNotice cameras={model.cameras} onOpenCameras={onOpenCameras} />

      {model.shots.length > 0 ? (
        <div
          className="video-program-shot-list"
          role="group"
          aria-label="Program shots"
        >
          {model.shots.map((shot) => {
            const selected = activeShot?.id === shot.id;
            return (
              <ToggleButton
                key={shot.id}
                quiet
                pressed={selected}
                onClick={() => model.selectShot(shot.id)}
              >
                {`${shotTimes.get(shot) ?? ""} · ${shot.source === "pinned" ? "Pinned" : "Auto"}`}
              </ToggleButton>
            );
          })}
        </div>
      ) : null}

      {model.inspector.visible ? (
        <div
          className="video-program-inspector"
          role="region"
          aria-label="Shot inspector"
        >
          <div className="video-program-inspector-header">
            <div className="video-program-inspector-titles">
              <h4 className="video-program-card-title">
                {model.inspector.hasShot
                  ? `${model.inspector.heading}: ${model.inspector.title}`
                  : model.inspector.title}
              </h4>
              {model.inspector.hasShot ? (
                <span className="video-program-readout">
                  {`${model.inspector.durationLabel} · ${model.inspector.source === "pinned" ? "Pinned" : "Auto"}`}
                </span>
              ) : null}
            </div>
            <div className="video-program-inspector-badges">
              {model.inspector.lockBadge ? (
                <Pill tone={model.inspector.pinned ? "warning" : "neutral"}>
                  {model.inspector.lockBadge}
                </Pill>
              ) : null}
              {model.inspector.reviewed ? (
                <Pill tone="ok">Reviewed</Pill>
              ) : null}
            </div>
          </div>

          {model.inspector.hasShot && activeShot ? (
            <>
              <ShotSections shotId={activeShot.id} handlers={handlers} />
              {onOpenMonitor ? (
                <div className="video-program-inspector-actions">
                  <Button onClick={() => onOpenMonitor(activeShot.cam)}>
                    Open Monitor
                  </Button>
                </div>
              ) : null}
            </>
          ) : (
            <div className="video-program-detail">
              {model.inspector.explanation}
            </div>
          )}
        </div>
      ) : null}

      {model.notice ? (
        <output className="video-program-notice" aria-live="polite">
          {model.notice}
        </output>
      ) : null}

      <InlineError message={model.error} />
    </section>
  );
}

function VideoProgramPanelHost({
  projectPath,
  ...props
}: VideoProgramPanelProps & { readonly projectPath: string }) {
  const projectTracks = useDaw((s) => s.project?.tracks);
  const program = useDaw((s) => s.project?.video);
  const handleSeek = useCallback((sec: number) => {
    void seekTransport(sec, null);
  }, []);

  const trackSpeakerById = useMemo(() => {
    const map: Record<string, string> = {};
    if (projectTracks) {
      for (const track of projectTracks) {
        const label = track.speaker?.trim() || track.label?.trim();
        if (track.id && label) {
          map[track.id] = label;
        }
      }
    }
    return map;
  }, [projectTracks]);

  const model = useVideoProgram({
    enabled: true,
    projectPath,
    program,
    trackSpeakerById,
    onSeek: handleSeek,
  });

  return <VideoProgramPanelView model={model} {...props} />;
}

/**
 * Host-only Video Program Director & Live Switching panel: renders nothing
 * when video is disabled, for guests, or on Home.
 */
export function VideoProgramPanel(props: VideoProgramPanelProps) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoProgramPanelHost projectPath={hostPath} {...props} />
  ) : null;
}
