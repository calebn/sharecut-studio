import { raceTimeout } from "../../utils/raceTimeout";
import { CAMERA_PICTURE } from "../cameraPermission";
import type { MediaStreamTrackLike } from "./browserVideoCapture";

const APPLY_TIMEOUT_MS = 3000;

/** How many lines the camera's picture has, held either way; null where it doesn't tell. */
export function pictureLines(camera: MediaStreamTrackLike): number | null {
  const { width, height } = camera.getSettings?.() ?? {};
  return width && height ? Math.min(width, height) : null;
}

/**
 * A copy of the camera with *lines* lines, in the camera's own shape. The camera itself
 * stays as it is, for the live picture and the preview. Whoever asks stops the copy.
 */
export async function openSmallerPicture(
  camera: MediaStreamTrackLike,
  lines: number,
): Promise<MediaStreamTrackLike> {
  const copy = camera.clone?.();
  if (!copy?.applyConstraints) {
    copy?.stop?.();
    throw new Error("This browser can't record a smaller picture");
  }
  try {
    const { width, height } = camera.getSettings?.() ?? {};
    if (!width || !height) throw new Error("The camera doesn't tell its size");
    const scale = lines / Math.min(width, height);
    // An encoder takes even sizes only.
    const even = (side: number) => 2 * Math.round((side * scale) / 2);
    await raceTimeout(
      copy.applyConstraints({
        width: even(width),
        height: even(height),
        frameRate: CAMERA_PICTURE.frameRate.ideal,
      }),
      APPLY_TIMEOUT_MS,
      () => {
        throw new Error("The camera's copy didn't get smaller in time");
      },
    );
    if ((pictureLines(copy) ?? 0) > lines) {
      throw new Error("The camera's picture stayed as large as it was");
    }
    return copy;
  } catch (err) {
    copy.stop?.();
    throw err;
  }
}
