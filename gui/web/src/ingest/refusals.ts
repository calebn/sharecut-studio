import { toastCopy } from "../utils/toastCatalog";
import { isAudioIngestFile, isOtherAudioFile, isVideoFile } from "./dropLabels";

/**
 * Why the files that can't be imported stay out, and what to do instead; empty when all can.
 * `cameras`: a video has a place of its own here.
 */
export function refusalLine(files: readonly File[], cameras: boolean): string {
  const say = (
    key:
      | "ingest.isVideo"
      | "ingest.videoOff"
      | "ingest.otherAudio"
      | "ingest.notAudio",
    refused: readonly File[],
  ) =>
    refused.length > 0 &&
    toastCopy(key, refused.length, refused[0]?.name ?? "");
  return [
    say(
      cameras ? "ingest.isVideo" : "ingest.videoOff",
      files.filter(isVideoFile),
    ),
    say("ingest.otherAudio", files.filter(isOtherAudioFile)),
    say(
      "ingest.notAudio",
      files.filter(
        (file) =>
          !isAudioIngestFile(file) &&
          !isVideoFile(file) &&
          !isOtherAudioFile(file),
      ),
    ),
  ]
    .filter(Boolean)
    .join(" ");
}
