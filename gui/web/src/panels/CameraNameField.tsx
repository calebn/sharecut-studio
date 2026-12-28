import { useId, useState } from "react";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import { InlineEdit } from "../system/InlineEdit";
import { DocumentCommand } from "../types/documentCommands.generated";
import { InlineError } from "../ui";
import { plainName } from "../utils/plainName";
import { toastCopy } from "../utils/toastCatalog";
import { sendVideoEdit } from "../video/videoEdits";

/** As at the import. */
const NAME_MAX_CHARS = 100;

/** The name of a camera, changed in place: Enter or leaving the field saves it. */
export function CameraNameField({
  cameraId,
  name,
  label,
}: {
  readonly cameraId: string;
  /** What buttons call the camera: with its number where it shares its name, or has none. */
  readonly name: string;
  /** What the list of cameras says, for as long as the project has none. */
  readonly label: string;
}) {
  const errorId = useId();
  const saved = useDaw(
    (state) =>
      state.project?.video?.cameras.find(({ id }) => id === cameraId)?.label ??
      label,
  );
  const { picked, pick, error, projectPath } = useVideoPick<string>(
    `camera-name:${cameraId}`,
  );
  const shown = picked ?? saved;
  /** The name it had when it was left empty. */
  const [leftEmpty, setLeftEmpty] = useState<string | null>(null);
  if (leftEmpty !== null && leftEmpty !== shown) setLeftEmpty(null);
  const problem =
    leftEmpty !== null
      ? `A camera needs a name, so this one is still called ${name}.`
      : error;

  const save = (next: string) => {
    setLeftEmpty(next ? null : shown);
    if (!next) return false;
    void pick(
      next,
      () =>
        sendVideoEdit(projectPath, DocumentCommand.SetCameraLabel, {
          camera_id: cameraId,
          label: next,
          instead_of: shown,
        }),
      {
        done: toastCopy("program.renamed", name, next),
        queued: toastCopy("program.queued"),
      },
    );
  };

  return (
    <>
      <InlineEdit
        className="video-ingest-name"
        label={`Name of ${name}`}
        placeholder={name}
        maxLength={NAME_MAX_CHARS}
        trim={plainName}
        commitOnUnmount
        describedBy={problem ? errorId : undefined}
        value={shown}
        onCommit={save}
        onEnd={(how) => {
          if (how === "escape") setLeftEmpty(null);
        }}
      />
      <InlineError id={errorId} message={problem} />
    </>
  );
}
