import type { VideoReframeModel } from "../hooks/useVideoReframe";
import { SegmentedControl, ToggleButton } from "../ui";
import { MAX_ZOOM, MIN_ZOOM } from "../video/videoReframeMath";
import { StepPair } from "./StepPair";

const WHOLE_REASON =
  "All of the picture shows. Choose Fill the frame to crop it.";

/** Fill the frame or show all of the picture, and the buttons that move and zoom the crop. */
export function ReframeCropSteps({
  model,
  fourFiveReason,
}: {
  readonly model: VideoReframeModel;
  /** Why 4:5 has no choice of its own, or undefined in another shape. */
  readonly fourFiveReason: string | undefined;
}) {
  const { cx, cy, zoom, whole } = model.framing;
  const step = (label: string, run: () => void, end: string | false) => ({
    label,
    limit: whole ? WHOLE_REASON : end || undefined,
    step: run,
  });
  return (
    <>
      <SegmentedControl label="Picture in the frame">
        <ToggleButton
          quiet
          pressed={!whole}
          disabledReason={fourFiveReason}
          onClick={() => model.setWhole(false)}
        >
          Fill the frame
        </ToggleButton>
        <ToggleButton
          quiet
          pressed={whole}
          disabledReason={fourFiveReason}
          onClick={() => model.setWhole(true)}
        >
          Show all of it
        </ToggleButton>
      </SegmentedControl>
      <StepPair
        less={step(
          "Nudge left",
          () => model.nudgeCenter(-0.05, 0),
          cx <= 0 && "The crop is at the left edge.",
        )}
        more={step(
          "Nudge right",
          () => model.nudgeCenter(0.05, 0),
          cx >= 1 && "The crop is at the right edge.",
        )}
      />
      <StepPair
        less={step(
          "Nudge up",
          () => model.nudgeCenter(0, -0.05),
          cy <= 0 && "The crop is at the top edge.",
        )}
        more={step(
          "Nudge down",
          () => model.nudgeCenter(0, 0.05),
          cy >= 1 && "The crop is at the bottom edge.",
        )}
      />
      <StepPair
        less={step(
          "Zoom out",
          () => model.stepZoom(-0.25),
          zoom <= MIN_ZOOM && "Already zoomed all the way out.",
        )}
        more={step(
          "Zoom in",
          () => model.stepZoom(0.25),
          zoom >= MAX_ZOOM && "Already zoomed all the way in.",
        )}
      />
    </>
  );
}
