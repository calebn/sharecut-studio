import { useId, useLayoutEffect, useRef } from "react";
import type {
  VideoCameraPreflightResponse,
  VideoPreflightFileResponse,
} from "../api";
import { focusWasDropped } from "../hooks/useRestoreButtonFocus";
import type { FolderCamera } from "../hooks/videoIngestModel";
import { formatBytes } from "../models";
import { Button, Pill } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { formatTimeShort } from "../utils/time";

const NO_PEOPLE: readonly FolderCamera[] = [];

const STORED = {
  reference: "stays where it is",
  clone: "copied into the project, takes no extra space",
  copy: "copied into the project",
} as const;

/** Where the file is once it is in, or that the project has it already, as after a Remove. */
function storedLine(file: VideoPreflightFileResponse): string | null {
  if (file.refusal || !file.storage_mode) return null;
  return file.storage_mode === "copy" && file.copy_bytes === 0
    ? "in the project folder already"
    : STORED[file.storage_mode];
}

const names = new Intl.ListFormat("en", { type: "conjunction" });

const filesLabel = (count: number) =>
  count === 1 ? "1 file" : `${count} files`;

function fileLine(file: VideoPreflightFileResponse): string {
  return [
    file.path,
    formatBytes(file.size_bytes),
    file.display_width && file.display_height
      ? `${file.display_width}x${file.display_height}`
      : null,
    file.duration_sec ? formatTimeShort(file.duration_sec) : null,
    storedLine(file),
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The space the import takes, in one sentence. Previews are an estimate. */
function spaceLine(plan: VideoCameraPreflightResponse): string {
  const needs = names.format([
    ...(plan.copy_bytes > 0 ? [`${formatBytes(plan.copy_bytes)} to copy`] : []),
    ...(plan.sound_bytes ? [`${formatBytes(plan.sound_bytes)} for sound`] : []),
    `about ${formatBytes(plan.preview_bytes)} for previews`,
  ]);
  const free =
    typeof plan.free_bytes === "number"
      ? ` ${formatBytes(plan.free_bytes)} is free.`
      : "";
  return plan.enough_space === false
    ? `Not enough disk space: it needs ${needs}.${free}`
    : `Needs ${needs}.${free}`;
}

const sameTimeLine = (them: string, then: string) =>
  `Some were recorded at the same time. If they are ${them}, ${then}`;

/** Who comes into the show with the sound of their files, or null for nobody. */
function newPeopleLine(
  plan: VideoCameraPreflightResponse,
  added: readonly FolderCamera[],
): string | null {
  const [person, ...more] = added;
  if (!person) return null;
  const files = person.sourcePaths.length === 1 ? "this file" : "these files";
  if (more.length > 0) {
    return `${names.format(added.map(({ label }) => label))} become new people. Each gets a track with the sound of their own files, and their camera beside it.`;
  }
  return [
    `${person.label} becomes a new person, with a track from the sound of ${files} and their camera beside it.`,
    plan.same_time
      ? sameTimeLine("two people", "import one person at a time.")
      : null,
  ]
    .filter(Boolean)
    .join(" ");
}

/** Whose the files are, where that is not plain from the form. */
function cameraLine(
  plan: VideoCameraPreflightResponse,
  accepted: number,
  camera: string | undefined,
  people: readonly FolderCamera[],
): string | null {
  if (accepted === 0) return null;
  if (people.length > 0) {
    const added = people.filter((person) => person.followsTrackId === null);
    return [
      added.length < people.length && "Each person gets a camera of their own.",
      newPeopleLine(plan, added),
    ]
      .filter(Boolean)
      .join(" ");
  }
  const told = [
    camera
      ? `Added to ${camera}.`
      : accepted > 1
        ? "They become one camera."
        : null,
    plan.same_time
      ? sameTimeLine("two cameras", "import one camera at a time.")
      : null,
  ];
  return told.filter(Boolean).join(" ") || null;
}

function importLabel(accepted: number, people: readonly FolderCamera[]) {
  const [person, ...more] = people;
  if (!person) return `Import ${filesLabel(accepted)}`;
  if (people.some(({ followsTrackId }) => followsTrackId !== null)) {
    return `Import ${people.length} cameras`;
  }
  return more.length === 0
    ? `Add ${person.label}`
    : `Add ${people.length} people`;
}

/**
 * Takes the keyboard from the button that opened the card, unless it moved on, and
 * tells `onHold` whenever the card gets it or loses it.
 */
function useKeyboardHandover(onHold: (held: boolean) => void) {
  const card = useRef<HTMLDivElement>(null);
  const hold = useRef(onHold);
  hold.current = onHold;
  useLayoutEffect(() => {
    // A browser may drop the focus of a button that turns disabled without any
    // event, so this follows where the person goes, not where the focus is.
    const follow = ({ target }: Event) => {
      hold.current(target instanceof Node && !!card.current?.contains(target));
    };
    document.addEventListener("focusin", follow);
    document.addEventListener("pointerdown", follow);
    if (focusWasDropped()) {
      card.current?.focus({ preventScroll: true });
    }
    return () => {
      document.removeEventListener("focusin", follow);
      document.removeEventListener("pointerdown", follow);
    };
  }, []);
  return card;
}

/**
 * What a camera import would do (#6033): every file with its size, where it is
 * kept and the disk space needed. The import runs on this card's button.
 */
export function VideoImportPlan({
  plan,
  camera,
  people = NO_PEOPLE,
  busy,
  blocked,
  onImport,
  onCancel,
  onHold,
}: {
  readonly plan: VideoCameraPreflightResponse;
  /** The camera that gets the files, or none for a new one. */
  readonly camera?: string;
  /** Whose cameras the files are, one each; empty when all are of the one camera of the form. */
  readonly people?: readonly FolderCamera[];
  readonly busy: boolean;
  /** Why the import can't run now, such as no track to follow. */
  readonly blocked?: string;
  readonly onImport: () => void;
  readonly onCancel: () => void;
  /** The keyboard came to the card or went elsewhere. */
  readonly onHold: (held: boolean) => void;
}) {
  const summary = useId();
  const card = useKeyboardHandover(onHold);
  const accepted = plan.files.filter((file) => !file.refusal).length;
  // Each person's camera is imported on its own, so a bad file only leaves out its own.
  const others =
    !plan.ready &&
    people.length > 0 &&
    accepted > 0 &&
    plan.enough_space !== false;
  const busyReason = busy ? BUSY_REASON : undefined;
  return (
    <div
      ref={card}
      className="video-ingest-card"
      role="group"
      aria-label="Check before import"
      aria-describedby={summary}
      tabIndex={-1}
    >
      <ul className="video-ingest-list">
        {plan.files.map((file, index) => (
          <li key={`${file.path}:${index}`} className="video-ingest-row">
            <span className="video-ingest-meta">{fileLine(file)}</span>
            {file.sound_note ? (
              <span className="video-ingest-meta">{file.sound_note}</span>
            ) : null}
            {file.refusal ? <Pill tone="warning">{file.refusal}</Pill> : null}
          </li>
        ))}
      </ul>
      <p id={summary} className="video-ingest-meta">
        {[
          accepted > 0
            ? `${filesLabel(accepted)}, ${formatBytes(plan.source_bytes)}. ${spaceLine(plan)}`
            : "None of these files can be imported.",
          cameraLine(plan, accepted, camera, people),
          plan.files.length > accepted && accepted > 0
            ? people.length > 0
              ? "The marked files are left out."
              : "Take the marked files out to import the rest."
            : null,
        ]
          .filter(Boolean)
          .join(" ")}
      </p>
      <div className="video-ingest-row">
        {plan.ready || others ? (
          <Button
            variant="primary"
            disabledReason={busyReason ?? blocked}
            onClick={onImport}
          >
            {busy
              ? "Working…"
              : others
                ? "Import the others"
                : importLabel(accepted, people)}
          </Button>
        ) : null}
        <Button disabledReason={busyReason} onClick={onCancel}>
          {plan.ready || others ? "Cancel" : "Close"}
        </Button>
      </div>
    </div>
  );
}
