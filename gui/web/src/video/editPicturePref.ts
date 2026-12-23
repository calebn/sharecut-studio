import type { DawStore } from "../state/types";
import { editArrangement } from "../utils/editArrangement";
import { createStoredSwitch } from "../utils/storedSwitch";

export const EDIT_PICTURE_STORAGE_KEY = "sharecut:edit:picture";

/** Whether Edit shows the picture above the Script (Shift+V). */
export const editPicture = createStoredSwitch(EDIT_PICTURE_STORAGE_KEY, true);

/** Whether the host's Review shows the picture above the Queue. */
export const reviewPictureSwitch = createStoredSwitch(
  "sharecut:review:host-picture",
  true,
);

/** Whether Edit has a place for the picture: cameras, and the Script beside the timeline. */
export function pictureOffered(
  s: Pick<DawStore, "programSession" | "project" | "shellBreakpoint">,
): boolean {
  return Boolean(
    s.programSession &&
      s.project?.video?.cameras.length &&
      editArrangement(s.shellBreakpoint) === "side",
  );
}
