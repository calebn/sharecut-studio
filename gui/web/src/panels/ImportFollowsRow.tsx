import { useId } from "react";
import type { ImportDraft } from "../hooks/videoIngestModel";
import { ToggleButton } from "../ui";
import type { VideoIngestTrackOption } from "../video/videoIngestTracks";

/** Whose camera an import brings in: one of the show's people, or someone new. */
export function ImportFollowsRow({
  draft,
  trackOptions,
  onFollow,
  onNewPerson,
}: {
  readonly draft: ImportDraft;
  readonly trackOptions: readonly VideoIngestTrackOption[];
  readonly onFollow: (trackId: string) => void;
  readonly onNewPerson: () => void;
}) {
  const hint = useId();
  const { followsTrackId, newPerson } = draft;
  return (
    <div className="video-ingest-row" role="group" aria-label="Follows">
      <span className="video-ingest-meta">Follows</span>
      {trackOptions.map((opt) => (
        <ToggleButton
          key={opt.id}
          quiet
          pressed={!newPerson && followsTrackId === opt.id}
          onClick={() => onFollow(opt.id)}
        >
          {opt.label}
        </ToggleButton>
      ))}
      <ToggleButton
        quiet
        pressed={newPerson}
        aria-describedby={newPerson ? hint : undefined}
        onClick={onNewPerson}
      >
        New person
      </ToggleButton>
      {newPerson ? (
        <span id={hint} className="video-ingest-meta">
          Their track is made from the sound of the files.
        </span>
      ) : null}
    </div>
  );
}
