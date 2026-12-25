import { useMemo } from "react";
import { useDawStore } from "../../state/dawStore";
import type { InspectorSection } from "../../system/InspectorSheet";
import type { Selection } from "../../types/project";
import { Button } from "../../ui";
import { formatSpanShort } from "../../utils/time";
import { openStudioFor } from "../../video/programShotActions";
import { overlayKindLabel } from "../../video/videoOverlaysModel";
import { note } from "./sheetNote";

export function useOverlaySections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const id = selection?.kind === "overlay" ? selection.id : null;
  const overlays = useDawStore((s) => s.project?.video?.overlays);
  return useMemo(() => {
    if (id === null) return null;
    const overlay = overlays?.find((entry) => entry.id === id);
    if (!overlay) {
      return [
        {
          id: "gone",
          rows: [{ id: "gone", control: note("That overlay can't be found") }],
        },
      ];
    }
    const { kind, label } = overlay;
    return [
      {
        id: "overlay",
        rows: [
          {
            id: "name",
            control: note(`${overlayKindLabel(kind)}: ${label}`),
          },
          {
            id: "span",
            control: note(
              `${formatSpanShort(overlay)} · ${(overlay.end - overlay.start).toFixed(1)} s`,
            ),
          },
          {
            id: "open",
            control: (
              <Button
                onClick={() =>
                  openStudioFor({
                    tab: "overlays",
                    shotId: null,
                    cameraId: null,
                  })
                }
              >
                Edit in Overlays
              </Button>
            ),
          },
        ],
      },
    ];
  }, [id, overlays]);
}
