import type { CaptionFileResponse } from "../api";
import { Button } from "../ui";
import { plural } from "../utils/format";
import { exportedName, exportedVideoAction } from "../video/exportedVideo";

/** Says that the caption file is in the export folder, with the way to it. */
export function ReframeCaptionFile({
  projectPath,
  file,
}: {
  readonly projectPath: string;
  readonly file: CaptionFileResponse | null;
}) {
  const action = file && exportedVideoAction(projectPath, file.output_relpath);
  return (
    <div className="video-reframe-row">
      <p className="video-reframe-meta" role="status">
        {file
          ? `Caption file ready: ${file.cue_count} ${plural(file.cue_count, "caption")}.`
          : ""}
      </p>
      {file && action ? (
        <Button
          aria-label={`${action.label}: ${exportedName(file.output_relpath)}`}
          onClick={() => void action.run()}
        >
          {action.label}
        </Button>
      ) : null}
    </div>
  );
}
