import { useRef, useState } from "react";
import { useViewportClass } from "../hooks/useViewportClass";
import { useModels } from "../models";
import { useDaw } from "../state/useDaw";
import { Sheet } from "../system/Sheet";
import { Button, SegmentedControl, ToggleButton } from "../ui";
import { PhoneVideoControls } from "./PhoneVideoControls";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

const VIDEO_STUDIO_LABEL = "Video studio";

function VideoStudioHostContent() {
  const phone = useViewportClass() === "phone";
  const [open, setOpen] = useState(false);
  const [compactView, setCompactView] = useState<"phone" | "workspace">(
    "phone",
  );
  const triggerRef = useRef<HTMLButtonElement>(null);

  const handleClose = () => {
    setOpen(false);
  };

  return (
    <aside className="video-studio-host" aria-label={VIDEO_STUDIO_LABEL}>
      <Button
        ref={triggerRef}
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
      >
        {open ? (
          phone ? (
            <div className="video-studio-sheet-body">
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
                      <h4 className="video-workspace-empty-title">
                        No video cameras yet
                      </h4>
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
            <VideoWorkspacePanel />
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
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const hasProject = useDaw((s) => s.project !== null);
  const projectPath = useDaw((s) => s.projectPath);
  const cleanPath = projectPath.trim();
  const hostActive =
    video &&
    guestMode === null &&
    hasProject &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");

  return hostActive ? <VideoStudioHostContent /> : null;
}
