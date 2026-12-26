import type { VideoCameraMediaResponse, VideoCameraResponse } from "../api";

/** A camera's label, with its number in the show where it has none or shares it. */
export function cameraName<Named extends { readonly label: string }>(
  camera: Named,
  cameras: readonly Named[],
): string {
  const label = camera.label.trim();
  const number = cameras.indexOf(camera) + 1;
  if (!label) return `Camera ${number}`;
  const shared = cameras.some(
    (other) => other !== camera && other.label.trim() === label,
  );
  return shared ? `${label} (camera ${number})` : label;
}

/** What to call a file of *camera*. */
export function cameraFileName(
  camera: VideoCameraResponse,
  media: VideoCameraMediaResponse,
): string {
  return media.label?.trim() || `File ${camera.media.indexOf(media) + 1}`;
}

/** The same with whose it is: two cameras can each have a "Part 1", or a C0001.MP4. */
export function fileOfCamera(
  camera: VideoCameraResponse,
  media: VideoCameraMediaResponse,
  cameras: readonly VideoCameraResponse[],
): string {
  return `${cameraFileName(camera, media)} of ${cameraName(camera, cameras)}`;
}
