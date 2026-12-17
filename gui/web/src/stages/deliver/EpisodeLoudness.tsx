import { useRef, useState } from "react";
import { Button, SegmentedControl, ToggleButton } from "../../ui";
import {
  type EpisodeSettings,
  type ExportOptions,
  LOUDNESS,
  type LoudnessId,
} from "./deliverLogic";

type HostedLoudness = NonNullable<
  Exclude<ExportOptions["loudness"], boolean | undefined>
>;

function summaryFor(
  choice: LoudnessId | null,
  defaultLoudness: LoudnessId,
): string {
  const effectiveId = choice ?? defaultLoudness;
  const entry = LOUDNESS.find((item) => item.id === effectiveId) ?? LOUDNESS[0];
  if (!entry) return "Loudness";
  const lufs = `${String(entry.lufs).replace("-", "−")} LUFS`;
  const kind = choice === null ? "Project default" : "One-off copy";
  return `Loudness · ${entry.label} ${lufs} · ${kind}`;
}

export function EpisodeLoudness({
  settings,
  hostedLoudness,
  partMode,
  options,
  loudnessNoteId,
  projectLoudnessNote,
  onSettings,
}: {
  settings: EpisodeSettings;
  hostedLoudness: HostedLoudness | undefined;
  partMode: boolean;
  options: ExportOptions;
  loudnessNoteId: string;
  projectLoudnessNote: React.ReactNode;
  onSettings: (next: EpisodeSettings) => void;
}) {
  const [open, setOpen] = useState(true);
  const changeBtn = useRef<HTMLButtonElement>(null);

  const hideSettings = options.hideSettings === true;
  if (hideSettings || options.loudness === false) return null;

  const renderButtons = () =>
    LOUDNESS.map((entry) => (
      <ToggleButton
        key={entry.id}
        quiet
        pressed={
          (hostedLoudness ? hostedLoudness.choice : settings.loudness) ===
          entry.id
        }
        onClick={() => {
          if (hostedLoudness) {
            hostedLoudness.onChoice(entry.id);
          } else {
            onSettings({ ...settings, loudness: entry.id });
          }
        }}
      >
        {entry.label}
        <span className="sys-mono dv-chip-size">
          {String(entry.lufs).replace("-", "−")}
        </span>
      </ToggleButton>
    ));

  if (hostedLoudness) {
    if (options.loading) {
      return <>{projectLoudnessNote}</>;
    }
    return (
      <>
        <div className="dv-field">
          <span className="dv-field-label">
            {summaryFor(
              partMode && hostedLoudness.choice === null
                ? null
                : hostedLoudness.choice,
              settings.loudness,
            )}
          </span>
          {!partMode ? (
            <Button
              ref={changeBtn}
              variant="link"
              aria-expanded={open}
              aria-label="Change loudness"
              onClick={() => setOpen((now) => !now)}
            >
              Change
            </Button>
          ) : null}
        </div>
        {open || partMode ? (
          <div
            className="dv-chips"
            role="group"
            aria-label="Loudness"
            aria-describedby={loudnessNoteId}
          >
            <ToggleButton
              quiet
              pressed={hostedLoudness.choice === null}
              onClick={() => hostedLoudness.onChoice(null)}
            >
              Project default
            </ToggleButton>
            {renderButtons()}
          </div>
        ) : null}
        {projectLoudnessNote}
      </>
    );
  }

  return (
    <>
      {projectLoudnessNote}
      {!options.loudnessNote ? (
        <div className="dv-field">
          <span className="dv-field-label">Loudness</span>
          <SegmentedControl label="Loudness">
            {renderButtons()}
          </SegmentedControl>
        </div>
      ) : null}
    </>
  );
}
