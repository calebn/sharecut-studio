import { useId } from "react";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import { DocumentCommand } from "../types/documentCommands.generated";
import { InlineError } from "../ui";
import { unavailableReason } from "../ui/disabledReason";
import { tip } from "../ui/tip";
import { toastCopy } from "../utils/toastCatalog";
import { sendVideoEdit } from "../video/videoEdits";
import {
  resolveTrackDisplayName,
  type VideoIngestTrackOption,
} from "../video/videoIngestTracks";

/**
 * Whose picture a camera has, by their dialogue track. The director shows the camera when
 * they talk. It is plain text while there is nobody else to pick.
 */
export function CameraFollowsField({
  cameraId,
  name,
  followsTrackId,
  trackOptions,
  disabledReason,
}: {
  readonly cameraId: string;
  readonly name: string;
  /** What the list of cameras says, for as long as the project has none. */
  readonly followsTrackId: string;
  readonly trackOptions: readonly VideoIngestTrackOption[];
  readonly disabledReason: string | undefined;
}) {
  const reason = unavailableReason(disabledReason);
  const selectId = useId();
  const errorId = useId();
  const saved = useDaw(
    (state) =>
      state.project?.video?.cameras.find(({ id }) => id === cameraId)
        ?.follows_track_id ?? followsTrackId,
  );
  // A track that is no person's any more, such as music now, still has a name.
  const savedName = useDaw(
    (state) =>
      trackOptions.find(({ id }) => id === saved)?.label ??
      (state.project?.tracks.find(({ id }) => id === saved)?.label.trim() ||
        "No one"),
  );
  const { picked, pick, busy, error, projectPath } = useVideoPick<string>(
    `camera-follows:${cameraId}`,
  );
  const known = trackOptions.some(({ id }) => id === saved);
  const others = trackOptions.some(({ id }) => id !== saved);
  if (!others) {
    return <span className="video-ingest-meta">{`Follows ${savedName}`}</span>;
  }

  const save = (trackId: string) =>
    void pick(
      trackId,
      () =>
        sendVideoEdit(projectPath, DocumentCommand.SetCameraFollows, {
          camera_id: cameraId,
          track_id: trackId,
        }),
      {
        done: toastCopy(
          "program.follows",
          name,
          resolveTrackDisplayName(trackId, trackOptions),
        ),
        queued: toastCopy("program.queued"),
      },
    );

  return (
    <div className="video-ingest-field">
      <label htmlFor={selectId}>Follows</label>
      <select
        id={selectId}
        className="video-ingest-input"
        aria-label={`${name} follows`}
        value={picked ?? saved}
        aria-busy={busy || undefined}
        disabled={reason !== undefined}
        {...tip(reason, { "aria-describedby": error ? errorId : undefined })}
        onChange={(event) => save(event.target.value)}
      >
        {known ? null : (
          // Its track is no dialogue track any more: say so rather than show another person.
          <option value={saved} disabled>
            {savedName}
          </option>
        )}
        {trackOptions.map(({ id, label }) => (
          <option key={id} value={id}>
            {label}
          </option>
        ))}
      </select>
      <InlineError id={errorId} message={error} />
    </div>
  );
}
