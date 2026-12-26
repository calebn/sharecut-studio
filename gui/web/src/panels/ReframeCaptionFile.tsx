import { isTauri } from "@tauri-apps/api/core";
import { useState } from "react";
import type { CaptionFormat, RenderedCaptionsResponse } from "../api";
import { copyText } from "../record/recordLinks";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { Button, InlineError } from "../ui";
import { plural } from "../utils/format";
import { shareOrSave } from "../utils/shareOrSave";
import { toastCopy } from "../utils/toastCatalog";

const FILE_TYPES: Readonly<Record<CaptionFormat, string>> = {
  ass: "text/plain",
  srt: "text/plain",
  vtt: "text/vtt",
};

/** Named after the show, without the characters that a file name can't hold. */
function captionFileName(show: string | null, fmt: CaptionFormat): string {
  const name = (show ?? "").replace(/[\\/:*?"<>|]+/g, "-").trim();
  return `${name ? `${name} captions` : "captions"}.${fmt}`;
}

/** Hands over the caption file. The desktop window can't save a download, so it copies. */
export function ReframeCaptionFile({
  file,
}: {
  readonly file: RenderedCaptionsResponse | null;
}) {
  const show = useDaw((s) => s.project?.meta.name ?? null);
  const [failed, setFailed] = useState<RenderedCaptionsResponse | null>(null);
  const copies = isTauri();
  const empty = file?.cue_count === 0;

  const handOver = async (made: RenderedCaptionsResponse) => {
    setFailed(null);
    try {
      if (copies) {
        await copyText(made.text);
        useDawStore.getState().announceStatus(toastCopy("captions.copied"));
        return;
      }
      const type = FILE_TYPES[made.fmt];
      await shareOrSave({
        blob: new Blob([made.text], { type }),
        filename: captionFileName(show, made.fmt),
        type,
      });
    } catch {
      setFailed(made);
    }
  };

  let line = "";
  if (file && empty) {
    line = "There are no words to caption yet. Transcribe the episode first.";
  } else if (file) {
    line = `Caption file ready: ${file.cue_count} ${plural(file.cue_count, "caption")}.`;
  }
  return (
    <div className="video-reframe-row">
      <p className="video-reframe-meta" role="status">
        {line}
      </p>
      {file && !empty ? (
        <Button onClick={() => void handOver(file)}>
          {copies ? "Copy captions" : "Download"}
        </Button>
      ) : null}
      <InlineError
        message={
          failed !== null && failed === file
            ? `Couldn't ${copies ? "copy the captions" : "save the caption file"}. Try again.`
            : null
        }
      />
    </div>
  );
}
