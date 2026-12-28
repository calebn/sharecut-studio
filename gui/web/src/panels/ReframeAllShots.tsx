import { useRef, useState } from "react";
import type { CropReframeAspect, VideoCameraResponse } from "../api";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useAutoFrameShots } from "../hooks/useAutoFrameShots";
import { useRestoreButtonFocus } from "../hooks/useRestoreButtonFocus";
import { useDaw } from "../state/useDaw";
import { Button, InlineError, SegmentedControl, ToggleButton } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { cameraName } from "../video/cameraNames";
import { asWireAspect } from "../video/videoReframeMath";
import { FaceModelNeed } from "./FaceModelNeed";

/** Frames every shot of the show, or of the picked camera, around the faces in it. */
export function ReframeAllShots({
  projectPath,
  aspect,
  cameras,
  cameraId,
  fourFiveReason,
}: {
  readonly projectPath: string;
  readonly aspect: CropReframeAspect;
  readonly cameras: readonly VideoCameraResponse[];
  /** The camera picked in the tab. */
  readonly cameraId: string | null;
  readonly fourFiveReason: string | undefined;
}) {
  const model = useAutoFrameShots(projectPath);
  const [onlyPicked, setOnlyPicked] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  useRestoreButtonFocus(model.busy, buttonRef);
  const picked = cameras.find((camera) => camera.camera_id === cameraId);
  const only = cameras.length > 1 && onlyPicked ? picked : undefined;
  const hasShots = useDaw(
    (s) =>
      s.project?.video?.shots.some(
        (shot) => only === undefined || shot.cam === only.camera_id,
      ) ?? false,
  );
  const wire = asWireAspect(aspect);
  const noShots = only
    ? `${cameraName(only, cameras)} has no shots in the show.`
    : "The show has no shots yet.";

  return (
    <>
      <div className="video-reframe-row">
        <Button
          ref={buttonRef}
          disabledReason={
            model.busy
              ? BUSY_REASON
              : (fourFiveReason ?? (hasShots ? undefined : noShots))
          }
          onClick={() => {
            if (!wire) return;
            void model.run({
              aspect: wire,
              cameraId: only?.camera_id ?? null,
            });
          }}
        >
          Auto-frame all shots
        </Button>
        {picked && cameras.length > 1 ? (
          <SegmentedControl label="Shots to auto-frame">
            <ToggleButton
              quiet
              pressed={!onlyPicked}
              onClick={() => setOnlyPicked(false)}
            >
              All cameras
            </ToggleButton>
            <ToggleButton
              quiet
              pressed={onlyPicked}
              onClick={() => setOnlyPicked(true)}
            >
              {`Only ${cameraName(picked, cameras)}`}
            </ToggleButton>
          </SegmentedControl>
        ) : null}
        <span className="video-reframe-meta">
          {model.result
            ? `Last run: ${model.result}`
            : "Each shot gets a crop that holds still. Framing a shot yourself pins it, and pinned shots keep their crop."}
        </span>
      </div>
      {model.job ? (
        <JobProgressRow
          title="Framing every shot"
          job={model.job}
          startingCopy="Starting…"
          cancellingCopy="Cancelling…"
          onCancelFailed={model.cancelFailed}
        />
      ) : null}
      <FaceModelNeed ask={model.faceModelAsk} />
      <InlineError message={model.error} />
    </>
  );
}
