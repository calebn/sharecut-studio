import { runPointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { editPicture } from "../video/editPicturePref";
import { ShowPicture } from "./ShowPicture";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

function hideInEdit(button: HTMLButtonElement) {
  const script = button.closest<HTMLElement>(".edit-script");
  const focused = document.activeElement === button;
  runPointerCommand("video.togglePicture");
  if (focused) script?.focus({ preventScroll: true });
}

/**
 * The show's picture above the Script in Edit, on a computer. Renders nothing
 * without video, while hidden, and while the Video studio shows its own.
 */
export function EditPicture() {
  const hostPath = useHostVideoProjectPath();
  const hasCameras = useDaw((s) => (s.project?.video?.cameras.length ?? 0) > 0);
  const studioOpen = useDawStore((s) => s.programSession?.studioOpen ?? false);
  const shown = editPicture.use();
  return hostPath !== null && hasCameras && shown && !studioOpen ? (
    <ShowPicture
      key={hostPath}
      projectPath={hostPath}
      className="edit-picture"
      angles
      onHide={hideInEdit}
    />
  ) : null;
}
