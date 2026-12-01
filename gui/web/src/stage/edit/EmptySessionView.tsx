import { type DragEventHandler, useId } from "react";
import { StartTile } from "../../system/StartTile";
import { SystemIcon } from "../../system/SystemIcon";

export interface EmptySessionViewProps {
  over: boolean;
  fileCount: number;
  phone?: boolean;
  /** Set when the Record stage is closed to this link: the tile is disabled and says why. */
  recordDisabledReason?: string;
  onDragOver: DragEventHandler<HTMLElement>;
  onDragLeave: DragEventHandler<HTMLElement>;
  onDrop: DragEventHandler<HTMLElement>;
  onImport: () => void;
  onRecord: () => void;
}

/** An episode with no tracks: one centered drop target holding the two Start tiles. */
export function EmptySessionView({
  over,
  fileCount,
  phone = false,
  recordDisabledReason,
  onDragOver,
  onDragLeave,
  onDrop,
  onImport,
  onRecord,
}: EmptySessionViewProps) {
  const hintId = useId();
  const tile = phone ? "phone-stack" : "160x96";
  return (
    <div
      role="presentation"
      className="empty-session-wrap"
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <div
        className={`empty-session-target${phone ? " empty-session-target--phone" : ""}`}
        data-over={over || undefined}
      >
        <SystemIcon name="audio-waveform" size={48} />
        <section
          className="empty-session-tiles"
          aria-label="Start"
          aria-describedby={hintId}
        >
          <StartTile
            kind="import"
            size={tile}
            state={over ? "drag-hover" : "rest"}
            dragCount={fileCount}
            onActivate={onImport}
          />
          <StartTile
            kind="record"
            size={tile}
            state={recordDisabledReason ? "disabled" : "rest"}
            disabledReason={recordDisabledReason}
            onActivate={onRecord}
          />
        </section>
        <p id={hintId} className="empty-session-hint">
          One file per person works best.
        </p>
      </div>
    </div>
  );
}
