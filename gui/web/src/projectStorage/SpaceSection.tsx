import { useEffect, useRef, useState } from "react";
import type { StoragePanelResponse } from "../api";
import { Button, InlineConfirm } from "../ui";
import { useDisabledReasonNote } from "../ui/disabledReason";
import type { StorageSheetProps } from "./StorageSheet";
import { Ending, Problems, RunLine, Section } from "./sheetParts";
import { JOB_OPEN } from "./storageCopy";
import { freeView, getBackView, holdsBack } from "./storageModel";

export function SpaceSection({
  panel,
  run,
  outcome,
  busy,
  error,
  onStop,
  onFetch,
  onFree,
}: Pick<
  StorageSheetProps,
  "run" | "outcome" | "busy" | "error" | "onStop" | "onFetch" | "onFree"
> & {
  panel: StoragePanelResponse;
}) {
  const view = getBackView(panel);
  const free = freeView(panel);
  const fetching = run?.kind === "storage_restore";
  const freeing = run?.kind === "storage_release";
  const ended = outcome && outcome.kind !== "storage_sync" ? outcome : null;
  const [asking, setAsking] = useState(false);
  const confirm = asking && !holdsBack(run) ? free?.confirm : null;
  const sectionRef = useRef<HTMLElement>(null);
  const askRef = useRef<HTMLButtonElement>(null);
  const kept = useRef(false);
  useEffect(() => {
    if (confirm || !kept.current) return;
    kept.current = false;
    askRef.current?.focus();
  }, [confirm]);
  const waiting = holdsBack(run)
    ? JOB_OPEN
    : busy !== null
      ? "Working."
      : undefined;
  const reason =
    panel.status.effective_mode === "hybrid"
      ? view?.disabledReason
      : panel.secrets_file
        ? "Make the key file private first."
        : "Connect the bucket first.";
  const { note, describedBy } = useDisabledReasonNote(
    view ? reason : undefined,
    "settings-sheet-help",
  );
  const running = fetching || freeing;
  if (!view && !free && !running && !ended) return null;
  return (
    <Section label="Space on this computer" ref={sectionRef}>
      {running ? (
        <>
          <RunLine
            text={
              run.job?.message ??
              (freeing ? "Freeing up space" : "Getting originals back")
            }
          />
          <div className="storage-sheet-actions">
            <Button onClick={onStop}>Stop</Button>
          </div>
        </>
      ) : (
        <>
          {free ? <p className="storage-sheet-line">{free.line}</p> : null}
          {confirm ? (
            <InlineConfirm
              prompt={confirm.prompt}
              keepLabel="Keep them here"
              actionLabel={confirm.action}
              onKeep={() => {
                kept.current = true;
                setAsking(false);
              }}
              onConfirm={() => {
                setAsking(false);
                sectionRef.current?.focus();
                onFree();
              }}
            />
          ) : free?.confirm ? (
            <div className="storage-sheet-actions">
              <Button
                ref={askRef}
                disabledReason={waiting}
                onClick={() => setAsking(true)}
              >
                Free up space…
              </Button>
            </div>
          ) : null}
          {view ? (
            <>
              <p className="storage-sheet-line">{view.line}</p>
              <div className="storage-sheet-actions">
                <Button
                  disabledReason={reason ?? waiting}
                  {...describedBy}
                  onClick={onFetch}
                >
                  Get originals back
                </Button>
              </div>
              {note}
            </>
          ) : null}
        </>
      )}
      {!running && ended ? <Ending outcome={ended} /> : null}
      <Problems error={error} />
    </Section>
  );
}
