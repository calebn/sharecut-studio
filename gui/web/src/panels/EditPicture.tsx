import { type MouseEvent, useEffect } from "react";
import { runPointerCommand } from "../commands/pointer";
import { useVideoMonitor } from "../hooks/useVideoMonitor";
import { useVideoMonitorOverlays } from "../hooks/useVideoMonitorOverlays";
import { useVideoProgram } from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import { Button, InlineError } from "../ui";
import { editPicture } from "../video/editPicturePref";
import { useFullHdPreviews } from "../video/fullHdPreviewPref";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import { programShown } from "../video/videoProgramViewModel";
import { MonitorStage } from "./MonitorStage";
import { ProgramAngleStrip } from "./ProgramAngleStrip";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

function noLabels() {
  return null;
}

function EditPictureHost({ projectPath }: { readonly projectPath: string }) {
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
    if (!visible) return undefined;
    const { patchProgramSession } = useDawStore.getState();
    patchProgramSession({ editPictureShown: true });
    return () => patchProgramSession({ editPictureShown: false });
  }, [visible]);

  const program = useVideoProgram({
    enabled: visible,
    projectPath,
    program: project?.video,
  });
  if (!visible && !error) return null;
  const hide = (event: MouseEvent<HTMLButtonElement>) => {
    const button = event.currentTarget;
    const script = button.closest<HTMLElement>(".edit-script");
    const focused = document.activeElement === button;
    runPointerCommand("video.togglePicture");
    if (focused) script?.focus({ preventScroll: true });
  };
  return (
    <section className="edit-picture" aria-label="Picture">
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
        ) : programShown(project?.video) ? (
          <ProgramAngleStrip model={program} />
        ) : null}
        <Button
          className="sys-icon-btn"
          onClick={hide}
          title="Hide picture"
          aria-label="Hide picture"
        >
          <SystemIcon name="eye-off" size={20} />
        </Button>
      </div>
    </section>
  );
}

/**
 * The show's picture above the Script in Edit, on a computer. Renders nothing
 * without video, while hidden, and while the Video studio shows its own.
 */
export function EditPicture() {
  const hostPath = useHostVideoProjectPath();
  const hasCameras = useDaw((s) => (s.project?.video?.cameras.length ?? 0) > 0);
  const studioOpen = useDawStore((s) => s.programSession?.studioOpen ?? false);
  const shown = editPicture.use();
  return hostPath !== null && hasCameras && shown && !studioOpen ? (
    <EditPictureHost key={hostPath} projectPath={hostPath} />
  ) : null;
}
