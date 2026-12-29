import { useId, useRef } from "react";
import { useRestoreButtonFocus } from "../hooks/useRestoreButtonFocus";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { plural } from "../utils/format";
import { formatStorageBytes } from "../video/videoStorageModel";
import { type OtherPreviewsModel, otherPreviewsSize } from "./useOtherPreviews";

const NEEDED_REASON =
  "Review links or open episodes use these previews, or their camera files are missing.";
const MADE_AGAIN_NOTE =
  "Previews are made again when you open their episode. When the video cache is full, those of the episode you haven't opened for the longest go first.";
const KEPT_NOTE =
  "Previews that a review link shows, that an open episode uses, or whose camera file is missing stay.";

/** Says that the drives of some episodes gave no answer, or nothing when all did. */
function noAnswer(verb: "count" | "reach", episodes: number): string | null {
  return episodes > 0
    ? `Couldn't ${verb} ${episodes} ${plural(episodes, "episode")}. Check that the drive is connected, then open Settings again.`
    : null;
}

/** The size row of the list above the button. */
export function OtherEpisodePreviewsRow({
  model,
}: {
  model: OtherPreviewsModel;
}) {
  return (
    <div className="settings-sheet-storage-row">
      <dt>Previews of other episodes</dt>
      <dd>{otherPreviewsSize(model)}</dd>
    </div>
  );
}

/** The button that clears the previews of every episode but the open one. */
export function OtherEpisodePreviews({ model }: { model: OtherPreviewsModel }) {
  const { previews, clearing, cleared, error, clear } = model;
  const helpId = useId();
  const clearRef = useRef<HTMLButtonElement>(null);
  const clearedRef = useRef<HTMLParagraphElement>(null);
  useRestoreButtonFocus(clearing, clearRef, clearedRef);
  const freeable = previews?.freeable_bytes ?? 0;
  const notReached = noAnswer("reach", cleared?.episodes_not_reached ?? 0);
  // After a clearing that says so, the same drives give the count no answer either.
  const notCounted = notReached
    ? null
    : noAnswer("count", previews?.episodes_not_counted ?? 0);
  const disabledReason = clearing
    ? BUSY_REASON
    : freeable === 0
      ? NEEDED_REASON
      : undefined;

  return (
    <>
      {previews !== null && previews.episodes > 0 ? (
        <>
          <div className="settings-sheet-actions">
            <Button
              ref={clearRef}
              disabledReason={disabledReason}
              aria-busy={clearing || undefined}
              aria-describedby={disabledReason ? undefined : helpId}
              onClick={() => void clear()}
            >
              {clearing
                ? "Clearing previews of other episodes…"
                : "Clear previews of other episodes"}
            </Button>
          </div>
          <p id={helpId} className="settings-sheet-help">
            {freeable > 0 ? `Frees ${formatStorageBytes(freeable)}. ` : null}
            {MADE_AGAIN_NOTE} {KEPT_NOTE}
          </p>
        </>
      ) : null}
      {notCounted ? <p className="settings-sheet-help">{notCounted}</p> : null}
      {cleared !== null ? (
        <p
          ref={clearedRef}
          className="settings-sheet-help"
          role="status"
          tabIndex={-1}
        >
          {cleared.bytes_freed > 0
            ? `Cleared ${formatStorageBytes(cleared.bytes_freed)} of previews of other episodes.`
            : "No previews of other episodes were cleared."}
          {notReached ? ` ${notReached}` : null}
        </p>
      ) : null}
      <InlineError message={error} />
    </>
  );
}
