import { useState } from "react";
import { useViewportClass } from "../hooks/useViewportClass";
import { VIDEO_SHEET_SHORTCUTS } from "../keymap/registryVideo";
import { SPACE_PLAYS } from "../keymap/typing";
import { ProgramBar } from "../stage/edit/ProgramBar";
import { useDawStore } from "../state/dawStore";
import { Sheet } from "../system/Sheet";
import { Button, SegmentedControl, ToggleButton } from "../ui";
import { PhoneVideoControls } from "./PhoneVideoControls";
import { ProgramSessionHost } from "./ProgramSessionHost";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

const VIDEO_STUDIO_LABEL = "Video studio";

function VideoStudioHostContent({ hostPath }: { readonly hostPath: string }) {
  const phone = useViewportClass() === "phone";
  const open = useDawStore((s) => s.programSession?.studioOpen ?? false);
  const setOpen = (studioOpen: boolean) =>
    useDawStore.getState().patchProgramSession({ studioOpen });
  const [compactView, setCompactView] = useState<"phone" | "workspace">(
    "phone",
  );

  const handleClose = () => {
    setOpen(false);
  };

  return (
    <aside className="video-studio-host" aria-label={VIDEO_STUDIO_LABEL}>
      <ProgramSessionHost hostPath={hostPath} />
      <Button
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        Video
      </Button>
      <Sheet
        form={phone ? "bottom" : "end"}
        open={open}
        onClose={handleClose}
        title={VIDEO_STUDIO_LABEL}
        panelClassName="video-studio-sheet"
        shortcuts={VIDEO_SHEET_SHORTCUTS}
      >
        {open ? (
          phone ? (
            <div className="video-studio-sheet-body">
              <ProgramBar withPlay />
              <SegmentedControl label="Video view" role="radiogroup">
                <ToggleButton
                  quiet
                  role="radio"
                  aria-checked={compactView === "phone"}
                  pressed={compactView === "phone"}
                  onClick={() => setCompactView("phone")}
                >
                  Controls
                </ToggleButton>
                <ToggleButton
                  quiet
                  role="radio"
                  aria-checked={compactView === "workspace"}
                  pressed={compactView === "workspace"}
                  onClick={() => setCompactView("workspace")}
                >
                  Workspace
                </ToggleButton>
              </SegmentedControl>
              {compactView === "phone" ? (
                <PhoneVideoControls
                  emptyFallback={
                    <div className="video-workspace-empty">
                      <h3 className="video-workspace-empty-title">
                        No video cameras yet
                      </h3>
                      <p className="video-workspace-empty-copy">
                        Open Workspace to add or link a camera.
                      </p>
                      <div>
                        <Button onClick={() => setCompactView("workspace")}>
                          Open Workspace
                        </Button>
                      </div>
                    </div>
                  }
                />
              ) : (
                <VideoWorkspacePanel />
              )}
            </div>
          ) : (
            <div className="video-studio-sheet-body" {...SPACE_PLAYS}>
              <ProgramBar withPlay />
              <VideoWorkspacePanel />
            </div>
          )
        ) : null}
      </Sheet>
    </aside>
  );
}

/**
 * Host-only `PODCAST_VIDEO`-gated Studio entry point (`VID-08` Slice 4):
 * renders `null` with zero DOM nodes and zero network calls when video is
 * disabled, for guests, on Home, or when no host episode is open.
 */
export function VideoStudioHost() {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoStudioHostContent hostPath={hostPath} />
  ) : null;
}
