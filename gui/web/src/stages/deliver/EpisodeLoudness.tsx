import { useRef, useState } from "react";
import { LoudnessControl } from "../../system/LoudnessControl";
import { Button } from "../../ui";
import { loudnessOf, lufsText, nearestLoudness } from "../../utils/loudness";
import type {
  EpisodeSettings,
  ExportOptions,
  LoudnessId,
} from "./deliverLogic";

type HostedLoudness = NonNullable<
  Exclude<ExportOptions["loudness"], boolean | undefined>
>;

/** The preset the row names, and the text it shows: the project's own number for its default. */
function summaryFor(
  choice: LoudnessId | null,
  fallback: LoudnessId,
  projectLufs: number | undefined,
): { text: string; hint?: string } {
  const id =
    choice ??
    (projectLufs === undefined ? fallback : nearestLoudness(projectLufs));
  const entry = loudnessOf(id);
  const lufs = choice === null ? (projectLufs ?? entry?.lufs) : entry?.lufs;
  const preset = lufs === entry?.lufs ? entry : undefined;
  const name = preset ? `${preset.label} ` : "";
  const kind = choice === null ? "Project default" : "One-off copy";
  return {
    hint: preset?.hint,
    text: `Loudness · ${name}${lufsText(lufs ?? -16)} LUFS · ${kind}`,
  };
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
  const [open, setOpen] = useState(false);
  const change = useRef<HTMLButtonElement>(null);

  const hideSettings = options.hideSettings === true;
  if (hideSettings || options.loudness === false) return null;

  if (hostedLoudness) {
    if (options.loading) {
      return <>{projectLoudnessNote}</>;
    }
    const summary = summaryFor(
      partMode && hostedLoudness.choice === null ? null : hostedLoudness.choice,
      settings.loudness,
      hostedLoudness.defaultLufs,
    );
    return (
      <>
        <div className="dv-field">
          <span className="dv-field-label">{summary.text}</span>
          {!partMode ? (
            <Button
              ref={change}
              variant="link"
              aria-expanded={open}
              aria-label="Change loudness"
              onClick={() => setOpen((now) => !now)}
            >
              Change
            </Button>
          ) : null}
        </div>
        {summary.hint ? <p className="dv-note">{summary.hint}</p> : null}
        {open || partMode ? (
          <div className="dv-field">
            <LoudnessControl
              projectDefault
              value={hostedLoudness.choice}
              describedBy={loudnessNoteId}
              onChange={(choice) => {
                hostedLoudness.onChoice(choice);
                if (partMode) return;
                setOpen(false);
                change.current?.focus();
              }}
            />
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
          <LoudnessControl
            value={settings.loudness}
            onChange={(loudness) =>
              loudness && onSettings({ ...settings, loudness })
            }
          />
          <p className="dv-note">{loudnessOf(settings.loudness)?.hint}</p>
        </div>
      ) : null}
    </>
  );
}
