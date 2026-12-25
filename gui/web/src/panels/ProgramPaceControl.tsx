import { useId } from "react";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import {
  DocumentCommand,
  type SetDirectorParamsPayload,
} from "../types/documentCommands.generated";
import { InlineError, SegmentedControl, ToggleButton } from "../ui";
import { toastCopy } from "../utils/toastCatalog";
import { sendVideoEdit } from "../video/videoEdits";

type Pace = {
  readonly label: string;
  readonly help: string;
  readonly settings: Required<
    Pick<
      SetDirectorParamsPayload,
      "min_shot_sec" | "max_shot_sec" | "interjection_sec"
    >
  >;
};

const OWN_SETTINGS =
  "This show has settings of its own for how often it switches cameras.";

/** Normal is what a new show starts with (`Director` in models/video.py). */
const PACES: readonly Pace[] = [
  {
    label: "Calm",
    help: "Switches less: shots of 4 to 20 seconds. Replies under 1.5 seconds don't switch the camera.",
    settings: { min_shot_sec: 4, max_shot_sec: 20, interjection_sec: 1.5 },
  },
  {
    label: "Normal",
    help: "Shots of 2 to 12 seconds. Replies under 0.8 seconds don't switch the camera.",
    settings: { min_shot_sec: 2, max_shot_sec: 12, interjection_sec: 0.8 },
  },
  {
    label: "Quick",
    help: "Switches more: shots of 1 to 7 seconds. Replies under 0.5 seconds don't switch the camera.",
    settings: { min_shot_sec: 1, max_shot_sec: 7, interjection_sec: 0.5 },
  },
];

const paceOf = (director: Readonly<Record<string, unknown>> | undefined) =>
  PACES.find(({ settings }) =>
    Object.entries(settings).every(([key, sec]) => director?.[key] === sec),
  )?.label;

/** How often the director switches cameras. None is pressed for other shot lengths. */
export function ProgramPaceControl() {
  const helpId = useId();
  const errorId = useId();
  const saved = useDaw((state) => paceOf(state.project?.video?.director));
  const { picked, pick, busy, error, projectPath } =
    useVideoPick<string>("program-pace");
  const shown = picked ?? saved;
  return (
    <div aria-busy={busy || undefined}>
      <SegmentedControl
        label="How often the show switches cameras"
        describedBy={error ? `${helpId} ${errorId}` : helpId}
      >
        {PACES.map(({ label, settings }) => (
          <ToggleButton
            key={label}
            quiet
            pressed={shown === label}
            onClick={() => {
              if (shown === label) return;
              void pick(
                label,
                () =>
                  sendVideoEdit(
                    projectPath,
                    DocumentCommand.SetDirectorParams,
                    settings,
                  ),
                {
                  done: toastCopy("program.pace", label),
                  queued: toastCopy("program.queued"),
                },
              );
            }}
          >
            {label}
          </ToggleButton>
        ))}
      </SegmentedControl>
      <p id={helpId} className="ui-field-hint">
        {PACES.find(({ label }) => label === shown)?.help ?? OWN_SETTINGS}
      </p>
      <InlineError id={errorId} message={error} />
    </div>
  );
}
