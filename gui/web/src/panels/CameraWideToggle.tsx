import { useId } from "react";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import { DocumentCommand } from "../types/documentCommands.generated";
import { InlineError, ToggleButton } from "../ui";
import { toastCopy } from "../utils/toastCatalog";
import { sendVideoEdit } from "../video/videoEdits";

/**
 * Whether a camera shows everyone. The director covers cuts with such a camera, and W
 * switches to the first one that is synced.
 */
export function CameraWideToggle({
  cameraId,
  name,
  disabledReason,
}: {
  readonly cameraId: string;
  readonly name: string;
  readonly disabledReason: string | undefined;
}) {
  const errorId = useId();
  const saved = useDaw(
    (state) =>
      state.project?.video?.cameras.find(({ id }) => id === cameraId)?.wide ??
      false,
  );
  const { picked, pick, busy, error, projectPath } = useVideoPick<boolean>(
    `camera-wide:${cameraId}`,
  );
  const shown = picked ?? saved;
  return (
    <>
      <ToggleButton
        pressed={shown}
        aria-label={`${name} shows everyone`}
        aria-busy={busy || undefined}
        aria-describedby={error ? errorId : undefined}
        disabledReason={disabledReason}
        title="The show uses this camera to cover cuts and break up long shots."
        onClick={() =>
          void pick(
            !shown,
            () =>
              sendVideoEdit(projectPath, DocumentCommand.SetCameraWide, {
                camera_id: cameraId,
                wide: !shown,
              }),
            {
              done: toastCopy(shown ? "program.notWide" : "program.wide", name),
              queued: toastCopy("program.queued"),
            },
          )
        }
      >
        Shows everyone
      </ToggleButton>
      <InlineError id={errorId} message={error} />
    </>
  );
}
