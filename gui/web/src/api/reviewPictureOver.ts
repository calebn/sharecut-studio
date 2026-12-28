import type {
  GuestReviewPictureCaption,
  GuestReviewPictureLayer,
} from "../types/reviewPicture";
import { ApiError } from "../utils/apiError";
import { apiFetch } from "./http";

const SPENT = new Set(["review_picture_bytes", "relay_video_month"]);

/** Whether the host refused a picture because the link sent all the video it may for now. */
export function isPictureTrafficSpent(failure: unknown): boolean {
  if (!(failure instanceof ApiError) || failure.status !== 429) return false;
  const body = failure.body as { detail?: { bucket?: string } } | null;
  return SPENT.has(body?.detail?.bucket ?? "");
}

/** One overlay of a review link alone in the frame, as an export draws it. */
export async function drawReviewOverlay(
  projectKey: string,
  {
    id,
    look,
    atSec,
  }: {
    readonly id: GuestReviewPictureLayer["key"];
    /** Another look is another address, so that no older picture is kept for it. */
    readonly look: string;
    /** How far into the overlay, for a clip that moves. */
    readonly atSec: number;
  },
  signal?: AbortSignal,
): Promise<Blob> {
  const guest = `/over/${encodeURIComponent(id)}?at_sec=${atSec}&v=${encodeURIComponent(look)}`;
  const res = await apiFetch(projectKey, { guest }, { signal });
  return res.blob();
}

/** One caption of a review link as an export draws it, see-through. */
export async function drawReviewCaption(
  projectKey: string,
  { key }: Pick<GuestReviewPictureCaption, "key">,
  look: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const guest = `/caption/${encodeURIComponent(key)}?v=${encodeURIComponent(look)}`;
  const res = await apiFetch(projectKey, { guest }, { signal });
  return res.blob();
}
