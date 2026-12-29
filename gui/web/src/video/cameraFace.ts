import type { VideoCameraResponse } from "../api";
import type { ProgramView } from "../types/project.generated";
import { DEFAULT_SPRITE_COLS, DEFAULT_SPRITE_ROWS } from "./filmstripSprites";
import type { SheetFrame } from "./shotLane";
import {
  cameraCropFor,
  deriveSourceAspect,
  framingToNormalizedBox,
  type NormalizedFrameBox,
  savedCameraCrops,
  shownCameraCrop,
} from "./videoReframeMath";

/** The shape of the picture on a camera's button, whatever shape the show has. */
const FACE_ASPECT = "16:9";

/**
 * The part of a camera's picture that its button shows: its saved crop, or the middle.
 * It always fills the button, so a camera that shows all of its picture is cut here.
 */
export function faceCrop(
  program: ProgramView | null | undefined,
  camera: VideoCameraResponse | undefined,
  quickFp: string,
): NormalizedFrameBox {
  const saved = camera
    ? cameraCropFor(savedCameraCrops(program, camera.camera_id), FACE_ASPECT)
    : null;
  return framingToNormalizedBox(
    { ...shownCameraCrop(saved, FACE_ASPECT), whole: false },
    {
      targetAspect: FACE_ASPECT,
      sourceAspect: deriveSourceAspect(camera, quickFp),
    },
  );
}

/**
 * Fills an element of any size with `crop` of one filmstrip frame. The host stretches
 * every picture to the shape of a frame, and the crop's own shape takes that back.
 */
export function faceBackground(
  { sheetUrl, col, row }: SheetFrame,
  crop: NormalizedFrameBox,
) {
  const across = ((col + crop.x) / (DEFAULT_SPRITE_COLS - crop.w)) * 100;
  const down = ((row + crop.y) / (DEFAULT_SPRITE_ROWS - crop.h)) * 100;
  const width = (DEFAULT_SPRITE_COLS / crop.w) * 100;
  const height = (DEFAULT_SPRITE_ROWS / crop.h) * 100;
  return {
    backgroundImage: `url("${sheetUrl}")`,
    backgroundSize: `${width.toFixed(2)}% ${height.toFixed(2)}%`,
    backgroundPosition: `${across.toFixed(2)}% ${down.toFixed(2)}%`,
  };
}
