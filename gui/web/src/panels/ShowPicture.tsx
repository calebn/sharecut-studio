import { isTauri } from "@tauri-apps/api/core";
import { type MouseEvent, type ReactNode, useEffect, useState } from "react";
import { useVideoMonitor } from "../hooks/useVideoMonitor";
import { useVideoMonitorOverlays } from "../hooks/useVideoMonitorOverlays";
import { useVideoProgram } from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import { Button, InlineError } from "../ui";
import { useFullHdPreviews } from "../video/fullHdPreviewPref";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import {
  closePictureWindow,
  openPictureWindow,
  usePictureWindow,
} from "../video/pictureWindow";
import { programShown } from "../video/videoProgramViewModel";
import { MonitorStage } from "./MonitorStage";
import { ProgramAngleStrip } from "./ProgramAngleStrip";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

const OPEN_WINDOW = "Open the picture in its own window";
const WINDOW_REFUSED =
  "Your browser didn't open the window. Allow pop-ups for this page, then try again.";

function noLabels() {
  return null;
}

type ShowPictureProps = {
  readonly projectPath: string;
  readonly className: string;
  /** Offers the cameras under it, and Alt+1–9. */
  readonly angles?: boolean;
  readonly onHide: (button: HTMLButtonElement) => void;
};

/** Plays the show as it is cut: its cameras, titles, b-roll and captions. */
function usePlayedShow(projectPath: string, enabled: boolean) {
  const isPlaying = useDaw(pictureRuns);
  const project = useDaw((s) => s.project);
  const model = useVideoMonitor({
    enabled,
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
  return {
    picture: model.visible ? (
      <>
        <MonitorStage
          model={model}
          overlays={overlays}
          projectPath={projectPath}
          captions={project?.video?.captions.enabled ?? false}
        >
          {noLabels}
        </MonitorStage>
        <VideoPrepareStatus model={model.prepare} />
      </>
    ) : null,
    problem: model.error ? (
      <>
        <InlineError message={model.error} />
        <Button onClick={() => void model.refresh()}>Try again</Button>
      </>
    ) : null,
  };
}

/** The row under the picture: the cameras, then what to do with the picture. */
function PictureBar({
  projectPath,
  previews,
  problem,
  onHide,
  children,
}: Pick<ShowPictureProps, "projectPath" | "onHide"> & {
  /** A picture that switches cameras and previews them. */
  readonly previews: boolean;
  /** Takes the cameras' place. */
  readonly problem: ReactNode;
  readonly children: ReactNode;
}) {
  const video = useDaw((s) => s.project?.video);
  // Alt+1–9 needs a picture to preview a camera in.
  useEffect(() => {
    if (!previews) return undefined;
    const { patchProgramSession } = useDawStore.getState();
    patchProgramSession({ editPictureShown: true });
    return () => patchProgramSession({ editPictureShown: false });
  }, [previews]);
  const program = useVideoProgram({
    enabled: previews,
    projectPath,
    program: video,
  });
  return (
    <div className="edit-picture-bar">
      {problem ??
        (previews && programShown(video) ? (
          <ProgramAngleStrip model={program} />
        ) : null)}
      <div className="edit-picture-actions">
        {children}
        <Button
          className="sys-icon-btn"
          onClick={(event: MouseEvent<HTMLButtonElement>) =>
            onHide(event.currentTarget)
          }
          tip={{ text: "Hide picture", drawnOnly: true }}
          aria-label="Hide picture"
        >
          <SystemIcon name="eye-off" size={20} />
        </Button>
      </div>
    </div>
  );
}

/** The show's picture as it is cut, for a page that holds more than the picture. */
export function ShowPicture({
  projectPath,
  className,
  angles = false,
  onHide,
}: ShowPictureProps) {
  const away = usePictureWindow() !== null;
  const { picture, problem } = usePlayedShow(projectPath, !away);
  const [refused, setRefused] = useState(false);
  // Back in the page, the row stays while the cameras load, and the focus with it.
  const [returning, setReturning] = useState(false);
  const loaded = picture !== null || problem !== null;
  if (returning !== (away || (returning && !loaded))) setReturning(!returning);
  if (!away && !returning && !loaded) return null;
  return (
    <section className={className} aria-label="Picture">
      {picture}
      <PictureBar
        projectPath={projectPath}
        previews={angles && (away || picture !== null)}
        problem={problem}
        onHide={onHide}
      >
        {/* One button, so that the keyboard keeps its place. The desktop app opens no windows for a page. */}
        {away || returning || (picture && !isTauri()) ? (
          <Button
            className={away ? undefined : "sys-icon-btn"}
            onClick={() =>
              away ? closePictureWindow() : setRefused(!openPictureWindow())
            }
            title={away ? undefined : OPEN_WINDOW}
            aria-label={away ? undefined : OPEN_WINDOW}
          >
            {away ? (
              "Put the picture back"
            ) : (
              <SystemIcon name="square-arrow-out-up-right" size={20} />
            )}
          </Button>
        ) : null}
      </PictureBar>
      <InlineError message={refused ? WINDOW_REFUSED : null} />
    </section>
  );
}

/** What the picture's own window holds. */
export function PictureWindowBody({
  projectPath,
}: Pick<ShowPictureProps, "projectPath">) {
  const { picture, problem } = usePlayedShow(projectPath, true);
  return (
    <main aria-label="Picture">
      {picture}
      {problem}
      {picture || problem ? null : <p role="status">Loading the picture…</p>}
    </main>
  );
}
