import { useId } from "react";
import type { VideoPresetId } from "../api";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import type { FrameRateResponse } from "../types/api.generated";
import {
  DocumentCommand,
  type OutputRate,
} from "../types/documentCommands.generated";
import { InlineError } from "../ui";
import { toastCopy } from "../utils/toastCatalog";
import {
  frameRateLabel,
  frameRateOptions,
  pickedOption,
  savedFrameRate,
} from "../video/exportFrameRates";
import { sendVideoEdit } from "../video/videoEdits";

/** The Program output each preset takes its rate from; the show has none for 4:5. */
const PRESET_OUTPUT: Readonly<Record<VideoPresetId, OutputRate["aspect"]>> = {
  youtube_4k: "16:9",
  youtube_1080p: "16:9",
  social_vertical: "9:16",
  social_square: "1:1",
  social_portrait: "9:16",
};

/** The frame rate that exports of a preset's shape use, saved as soon as one is picked. */
export function VideoFrameRateField({
  label,
  presetId,
  cameraFps,
}: {
  readonly label: string;
  readonly presetId: VideoPresetId;
  readonly cameraFps: FrameRateResponse | null | undefined;
}) {
  const selectId = useId();
  const noteId = useId();
  const errorId = useId();
  const outputs = useDaw((state) => state.project?.video?.outputs);
  const aspect = PRESET_OUTPUT[presetId];
  const { picked, pick, busy, error, projectPath } = useVideoPick<string>(
    `video-frame-rate ${aspect}`,
  );
  if (!outputs) return null;

  const shared = presetId === "social_portrait";
  const saved = savedFrameRate(outputs, aspect);
  const options = frameRateOptions(saved, cameraFps);

  const save = (key: string) => {
    const option = options.find((candidate) => candidate.key === key);
    if (!option) return;
    const { num, den } = option.rate;
    void pick(
      key,
      () =>
        sendVideoEdit(projectPath, DocumentCommand.SetOutputs, {
          outputs: [{ aspect, fps_num: num, fps_den: den }],
        }),
      {
        done: toastCopy("frameRate.saved", frameRateLabel(option.rate)),
        queued: toastCopy("frameRate.queued"),
      },
    );
  };

  return (
    <div className="video-export-field">
      <label htmlFor={selectId}>{label}</label>
      <select
        id={selectId}
        className="video-export-input"
        value={picked ?? pickedOption(options, saved)}
        aria-busy={busy || undefined}
        aria-describedby={
          [shared && noteId, error && errorId].filter(Boolean).join(" ") ||
          undefined
        }
        onChange={(event) => save(event.target.value)}
      >
        {options.map((option) => (
          <option key={option.key} value={option.key}>
            {option.label}
          </option>
        ))}
      </select>
      {shared && (
        <span id={noteId} className="video-export-meta">
          The same rate as 9:16
        </span>
      )}
      <InlineError id={errorId} message={error} />
    </div>
  );
}
