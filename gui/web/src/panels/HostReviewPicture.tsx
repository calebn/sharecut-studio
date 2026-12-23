import { useEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SystemIcon } from "../system/SystemIcon";
import { Button } from "../ui";
import { reviewPictureSwitch } from "../video/editPicturePref";
import { ShowPicture } from "./ShowPicture";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

/**
 * The show's picture above the host's Queue, so Hear before and after has a picture too.
 * Renders nothing without video, or while the Video studio shows its own. Guests have their own (`GuestReviewPicture`).
 */
export function HostReviewPicture() {
  const hostPath = useHostVideoProjectPath();
  const hasCameras = useDaw((s) => (s.project?.video?.cameras.length ?? 0) > 0);
  const studioOpen = useDawStore((s) => s.programSession?.studioOpen ?? false);
  const shown = reviewPictureSwitch.use();
  const showButton = useRef<HTMLButtonElement>(null);
  const hidByKeyboard = useRef(false);
  useEffect(() => {
    if (shown || !hidByKeyboard.current) return;
    hidByKeyboard.current = false;
    showButton.current?.focus({ preventScroll: true });
  }, [shown]);
  if (hostPath === null || !hasCameras || studioOpen) return null;
  if (!shown)
    return (
      <div className="review-host-picture-off">
        <Button
          ref={showButton}
          variant="link"
          onClick={() => reviewPictureSwitch.set(true)}
        >
          <SystemIcon name="eye" size={16} />
          Show picture
        </Button>
      </div>
    );
  return (
    <ShowPicture
      key={hostPath}
      projectPath={hostPath}
      className="edit-picture review-host-picture"
      onHide={(button) => {
        hidByKeyboard.current = document.activeElement === button;
        reviewPictureSwitch.set(false);
      }}
    />
  );
}
