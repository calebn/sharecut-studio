import type { ReactNode, Ref } from "react";
import { InlineError } from "../ui";
import { jobPhaseLine } from "../utils/pipelineProgress";
import type { StorageSheetError } from "./StorageSheet";
import { storageCodeCopy } from "./storageCopy";
import type { StorageOutcome } from "./storageRuns";

export const JOB_OPEN = storageCodeCopy("storage_job_running");

export function Problems({ error }: { error: StorageSheetError | null }) {
  if (!error) return null;
  return (
    <>
      <InlineError message={error.text} />
      {error.episodes?.length ? (
        <ul className="storage-sheet-names">
          {error.episodes.map((name) => (
            <li key={name}>{name}</li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

export function Section({
  label,
  children,
  ref,
}: {
  label: string;
  children: ReactNode;
  /** Takes focus when the control that had it goes away. */
  ref?: Ref<HTMLElement>;
}) {
  return (
    <section
      ref={ref}
      tabIndex={ref ? -1 : undefined}
      className="storage-sheet-section"
      aria-label={label}
    >
      <h3 className="settings-sheet-label">{label}</h3>
      {children}
    </section>
  );
}

export function Help({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <p id={id} className="settings-sheet-help">
      {children}
    </p>
  );
}

/** How the last job of a section ended. */
export function Ending({ outcome }: { outcome: StorageOutcome }) {
  return outcome.failed ? (
    <InlineError message={outcome.text} />
  ) : (
    <p className="settings-sheet-help" role="status">
      {outcome.text}
    </p>
  );
}

/** A running job's line. Its byte count moves all the time, so only the rest is announced. */
export function RunLine({ text }: { text: string }) {
  return (
    <>
      <p className="storage-sheet-line">{text}</p>
      <span className="sr-only" role="status">
        {jobPhaseLine(text)}
      </span>
    </>
  );
}
