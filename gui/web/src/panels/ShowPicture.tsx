import { type MouseEvent, useEffect } from "react";
import { useVideoMonitor } from "../hooks/useVideoMonitor";
import { useVideoMonitorOverlays } from "../hooks/useVideoMonitorOverlays";
import { useVideoProgram } from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import { Button, InlineError } from "../ui";
import { useFullHdPreviews } from "../video/fullHdPreviewPref";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import { programShown } from "../video/videoProgramViewModel";
import { MonitorStage } from "./MonitorStage";
import { ProgramAngleStrip } from "./ProgramAngleStrip";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

function noLabels() {
  return null;
}

/** The show's picture as it is cut, for a page that holds more than the picture. */
export function ShowPicture({
  projectPath,
  className,
  angles = false,
  onHide,
}: {
  readonly projectPath: string;
  readonly className: string;
  /** Offers the cameras under it, and Alt+1–9. */
  readonly angles?: boolean;
  readonly onHide: (button: HTMLButtonElement) => void;
}) {
  const isPlaying = useDaw(pictureRuns);
  const project = useDaw((s) => s.project);
  const model = useVideoMonitor({
    enabled: true,
    projectPath,
    getPlayheadSec: pictureSec,
    mode: isPlaying ? "playing" : "paused",
    hostLocal1080pOptIn: useFullHdPreviews(),
    followShow: true,
  });
  const overlays = useVideoMonitorOverlays({
    enabled: model.visible,
    projectPath,
    project,
    reloadEpoch: model.reloadEpoch,
  });
  const { visible, error } = model;
  // Alt+1–9 needs a picture to preview a camera in.
  useEffect(() => {
    if (!visible || !angles) return undefined;
    const { patchProgramSession } = useDawStore.getState();
    patchProgramSession({ editPictureShown: true });
    return () => patchProgramSession({ editPictureShown: false });
  }, [visible, angles]);

  const program = useVideoProgram({
    enabled: visible && angles,
    projectPath,
    program: project?.video,
  });
  if (!visible && !error) return null;
  return (
    <section className={className} aria-label="Picture">
      {visible ? (
        <MonitorStage
          model={model}
          overlays={overlays}
          projectPath={projectPath}
          captions={project?.video?.captions.enabled ?? false}
        >
          {noLabels}
        </MonitorStage>
      ) : null}
      {visible ? <VideoPrepareStatus model={model.prepare} /> : null}
      <div className="edit-picture-bar">
        <InlineError message={error} />
        {error ? (
          <Button onClick={() => void model.refresh()}>Try again</Button>
        ) : angles && programShown(project?.video) ? (
          <ProgramAngleStrip model={program} />
        ) : null}
        <Button
          className="sys-icon-btn"
          onClick={(event: MouseEvent<HTMLButtonElement>) =>
            onHide(event.currentTarget)
          }
          title="Hide picture"
          aria-label="Hide picture"
        >
          <SystemIcon name="eye-off" size={20} />
        </Button>
      </div>
    </section>
  );
}
