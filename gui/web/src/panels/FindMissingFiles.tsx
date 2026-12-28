import type { VideoIngestModel } from "../hooks/videoIngestModel";
import { Button } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";

/** The way back for several camera files at once. One that is missing has its own button. */
export function FindMissingFiles({
  model,
}: {
  readonly model: VideoIngestModel;
}) {
  const missing = model.cameras
    .flatMap((camera) => camera.media)
    .filter((media) => media.file_state === "missing").length;
  if (missing < 2) return null;
  return (
    <div className="video-ingest-row">
      <span className="video-ingest-meta">
        {`${missing} camera files aren't where they were.`}
      </span>
      <Button
        disabledReason={
          model.busy
            ? BUSY_REASON
            : !model.searchRootsText.trim()
              ? "Choose the folder or drive that has the files."
              : undefined
        }
        onClick={() => void model.findMissing()}
      >
        Find all missing files
      </Button>
    </div>
  );
}
