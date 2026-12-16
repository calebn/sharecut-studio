import { Button } from "../../ui";
import { type ExportPart, formatClock, plural } from "./deliverLogic";

export type InThisExportProps = {
  part: ExportPart;
  named?: boolean;
  hasTranscriptSection: boolean;
  chaptersCount: number;
  chaptersSkipped: boolean;
  showClips: boolean;
  clipsSkipped: boolean;
  approvedClips: number;
  clipIdeas: number;
  pendingCuts: number;
  onOpenChapters?: () => void;
};

/** Summary manifest of what the next export will contain and what is left out. */
export function InThisExport({
  part,
  named = false,
  hasTranscriptSection,
  chaptersCount,
  chaptersSkipped,
  showClips,
  clipsSkipped,
  approvedClips,
  clipIdeas,
  pendingCuts,
  onOpenChapters,
}: InThisExportProps) {
  const audioLine =
    part.mode === "part"
      ? `Part ${formatClock(part.start)}–${formatClock(part.end)}`
      : "Episode audio";

  return (
    <section className="dv-manifest" aria-label="In this export">
      <p className="dv-manifest-title">In this export</p>
      <ul className="dv-manifest-list">
        <li>{audioLine}</li>
        <li>
          {chaptersSkipped ? (
            "Chapters · skipped for this episode"
          ) : chaptersCount > 0 ? (
            `${plural(chaptersCount, "chapter")} · in a chapters file`
          ) : (
            <>
              No chapters yet ·{" "}
              {onOpenChapters ? (
                <Button
                  variant="link"
                  className="dv-bench-foot-btn"
                  aria-label="Go to Chapters"
                  onClick={onOpenChapters}
                >
                  Chapters <span aria-hidden="true">›</span>
                </Button>
              ) : (
                "Chapters"
              )}
            </>
          )}
        </li>
        {named ? (
          <li>Audio only</li>
        ) : hasTranscriptSection ? (
          <li>Captions and transcript</li>
        ) : null}
        {showClips && !clipsSkipped && approvedClips > 0 ? (
          <li>{plural(approvedClips, "clip")}</li>
        ) : null}
        {pendingCuts > 0 ? (
          <li className="dv-note">
            Left out: {plural(pendingCuts, "pending cut")}
          </li>
        ) : null}
        {showClips && !clipsSkipped && clipIdeas > 0 ? (
          <li className="dv-note">
            Left out: {plural(clipIdeas, "clip idea")} to decide
          </li>
        ) : null}
      </ul>
    </section>
  );
}
