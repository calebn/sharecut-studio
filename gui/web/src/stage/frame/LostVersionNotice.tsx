import { useState } from "react";
import { runPointerCommand } from "../../commands/pointer";
import { useDaw } from "../../state/useDaw";
import { relativeTime } from "../../utils/relativeTime";
import { readLocal, writeLocal } from "../../utils/storage";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";

/** Who the server names as the author of a version that only the history folder had. */
const FOUND_IN_HISTORY = "system:found-in-history";

const seenKey = (path: string) => `sharecut.lostVersions.seen:${path}`;

/** Tells a host that an older project file came back, and that History has the edits it lacks. */
export function LostVersionNotice({ guestShare }: { guestShare: boolean }) {
  const path = useDaw((s) => s.projectPath);
  const guestMode = useDaw((s) => s.guestMode);
  const found = useDaw((s) =>
    s.project?.history.snapshots?.findLast(
      (saved) => saved.author === FOUND_IN_HISTORY,
    ),
  );
  const [hidden, setHidden] = useState<string | null>(null);
  const shown =
    !guestShare &&
    guestMode === null &&
    path !== "" &&
    found !== undefined &&
    found.id !== hidden &&
    found.id !== readLocal(seenKey(path));

  useFrameAlert(
    FRAME_ALERT_PRIORITY.needsYou + 4,
    shown
      ? {
          state: "needs-you",
          title: "Another version of this episode is in History",
          detail: `Saved ${relativeTime(found.created_at, new Date())}, with edits that aren't here. A synced folder can put an older file back.`,
          action: {
            label: "Show in History",
            onAction: () =>
              runPointerCommand("stage.edit", { sheet: "history" }),
          },
          secondaryAction: {
            label: "Dismiss",
            onAction: () => {
              writeLocal(seenKey(path), found.id);
              setHidden(found.id);
            },
          },
        }
      : null,
  );
  return null;
}
