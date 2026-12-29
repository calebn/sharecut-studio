import { useState } from "react";
import { useViewportClass } from "../hooks/useViewportClass";
import { VIDEO_SHEET_SHORTCUTS } from "../keymap/registryVideo";
import { ProgramBar } from "../stage/edit/ProgramBar";
import { useDawStore } from "../state/dawStore";
import { Sheet, type SheetProps } from "../system/Sheet";
import { Button, SegmentedControl, ToggleButton } from "../ui";
import { PhoneVideoControls } from "./PhoneVideoControls";
import { ProgramSessionHost } from "./ProgramSessionHost";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

const VIDEO_STUDIO_LABEL = "Video studio";

/** The Video button, its sheet and the program session behind them. */
export function VideoStudio({ hostPath }: { readonly hostPath: string }) {
  const phone = useViewportClass() === "phone";
  const open = useDawStore((s) => s.programSession?.studioOpen ?? false);
  const setOpen = (studioOpen: boolean) =>
    useDawStore.getState().patchProgramSession({ studioOpen });
  const [compactView, setCompactView] = useState<"phone" | "workspace">(
    "phone",
  );
  // Only Workspace has the tab that Reframe…, Open Overlays or Inspect asks for.
  const asksForTab = useDawStore(
    (s) => (s.programSession?.studioIntent ?? null) !== null,
  );
  // On a phone: how much of the screen the sheet takes. It opens at half.
  const [detent, setDetent] = useState<SheetProps["detent"]>("half");
  if (!open && detent !== "half") setDetent("half");
  if (asksForTab && compactView !== "workspace") setCompactView("workspace");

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
        detent={detent}
        onDetentChange={setDetent}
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
                  sheetDetent={detent}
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
            <div className="video-studio-sheet-body">
              <ProgramBar withPlay />
              <VideoWorkspacePanel />
            </div>
          )
        ) : null}
      </Sheet>
    </aside>
  );
}
