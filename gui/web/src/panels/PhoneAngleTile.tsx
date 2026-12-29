import { type ComponentProps, type ReactNode, useMemo } from "react";
import type { VideoCameraResponse } from "../api";
import type { useShotLanePictures } from "../hooks/useShotLanePictures";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import type { ProgramGridLayout } from "../types/programSwitch";
import { Pill, ToggleButton } from "../ui";
import { faceBackground, faceCrop } from "../video/cameraFace";
import { planCompositorFrame } from "../video/compositorLayout";
import { pictureSec } from "../video/pictureClock";
import { sheetFrameAt } from "../video/shotLane";

/** The size a grid is drawn at; the drawing scales to its button. */
const GRID_DRAWING = { canvasWidth: 160, canvasHeight: 90, gutterPx: 6 };

/** The tiles of a grid, as an export places them. */
export function GridDrawing({
  layout,
}: {
  readonly layout: ProgramGridLayout;
}) {
  const { canvasWidth, canvasHeight, slots } = useMemo(
    () =>
      planCompositorFrame({
        layout,
        aspectRatio: "16:9",
        cameras: [],
        ...GRID_DRAWING,
      }),
    [layout],
  );
  return (
    <svg
      className="phone-video-face-grid"
      viewBox={`0 0 ${String(canvasWidth)} ${String(canvasHeight)}`}
      aria-hidden="true"
    >
      {slots.map(({ slotIndex, slotRect }) => (
        <rect key={slotIndex} {...slotRect} rx={4} />
      ))}
    </svg>
  );
}

/**
 * A camera at the moment of the picture, from the filmstrips that are ready, or a
 * camera symbol, which is also there while a filmstrip loads. A filmstrip has a frame every two seconds, and only a new frame
 * renders.
 */
export function CameraFace({
  cameraId,
  cameras,
  pictures: { timelines, sheetUrlOf },
}: {
  readonly cameraId: string | null | undefined;
  readonly cameras: readonly VideoCameraResponse[];
  readonly pictures: ReturnType<typeof useShotLanePictures>;
}) {
  const timeline = cameraId ? timelines?.[cameraId] : undefined;
  const frame = useDaw(() => sheetFrameAt(timeline, pictureSec(), sheetUrlOf));
  const program = useDawStore((s) => s.project?.video);
  const camera = cameras.find(({ camera_id }) => camera_id === cameraId);
  return (
    <>
      <SystemIcon name="camera" size={20} />
      {frame ? (
        <span
          className="phone-video-face-picture"
          style={faceBackground(
            frame,
            faceCrop(program, camera, frame.quickFp),
          )}
        />
      ) : null}
    </>
  );
}

/** A button of the phone's camera sheet: a picture over its name. */
export function PhoneAngleTile({
  label,
  live = false,
  pressed,
  children,
  ...button
}: Omit<ComponentProps<typeof ToggleButton>, "className" | "children"> & {
  readonly label: string;
  /** A live switch holds it. */
  readonly live?: boolean;
  /** The picture, which a screen reader skips. */
  readonly children: ReactNode;
}) {
  return (
    <ToggleButton
      className="phone-video-angle-tile"
      pressed={pressed}
      {...button}
    >
      <span className="phone-video-face" aria-hidden="true">
        {children}
        {pressed && !live ? (
          <span className="phone-video-face-mark">
            <SystemIcon name="check" size={16} />
          </span>
        ) : null}
      </span>
      <span className="phone-video-angle-name">{label}</span>
      {live ? (
        <>
          {" "}
          <Pill tone="warning">Live</Pill>
        </>
      ) : null}
    </ToggleButton>
  );
}
