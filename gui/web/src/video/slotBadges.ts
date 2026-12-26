import type { SlotBadge } from "./monitorSlotMedia";

const PREVIEW = { label: "Preview quality", tone: "neutral" } as const;
const NO_VIDEO = { label: "No video yet", tone: "neutral" } as const;

/** What a picture's badge says is on screen. */
export const SLOT_BADGES: Readonly<
  Record<
    SlotBadge,
    { readonly label: string; readonly tone: "neutral" | "ok" | "warning" }
  >
> = {
  full_res_still: { label: "Full quality", tone: "ok" },
  proxy_1080p_local: { label: "1080p preview", tone: "ok" },
  proxy_540p: PREVIEW,
  proxy_360p: PREVIEW,
  sprite_scrub: PREVIEW,
  no_camera_slate: NO_VIDEO,
  no_video: NO_VIDEO,
  no_picture: { label: "No picture here", tone: "neutral" },
  offline_slate: { label: "Offline", tone: "warning" },
};
