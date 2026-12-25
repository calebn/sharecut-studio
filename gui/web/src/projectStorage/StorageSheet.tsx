import {
  type ReactNode,
  type Ref,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import type {
  BucketInput,
  StorageBucketResponse,
  StoragePanelResponse,
} from "../api";
import { Sheet } from "../system/Sheet";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { Button, InlineConfirm, InlineError } from "../ui";
import { useDisabledReasonNote } from "../ui/disabledReason";
import { plural } from "../utils/format";
import {
  jobPhaseLine,
  pipelineProgressPercent,
} from "../utils/pipelineProgress";
import { BucketForm } from "./BucketForm";
import {
  fileReason,
  KEYS_ELSEWHERE,
  SUMMARY_FAILED,
  storageCodeCopy,
} from "./storageCopy";
import {
  copiesView,
  copyNotes,
  endpointHost,
  freeView,
  getBackView,
  unsupportedStorage,
  usesBucket,
} from "./storageModel";
import type { StorageJobKind, StorageOutcome } from "./storageRuns";

export const STORAGE_TITLE = "Storage";
const HERE_LABEL = "On this computer";
const HERE_HELP =
  "Originals stay on this computer. Nothing is copied to a bucket.";
const BUCKET_LABEL = "On this computer and in your bucket";
const EMPTY_BUCKETS =
  "Use any S3-compatible bucket, such as Cloudflare R2, Backblaze B2 or AWS S3.";
const JOB_OPEN = storageCodeCopy("storage_job_running");
const CONNECT_ELSEWHERE_FIRST =
  "Connect a bucket on the computer that runs ShareCut first.";

export type StorageSection = "where" | "copies" | "space" | "buckets";

export type StorageSheetError = {
  section: StorageSection;
  text: string;
  /** Episodes that keep a bucket from being removed. */
  episodes?: string[];
};

export type StorageSheetProps = {
  open: boolean;
  onClose: () => void;
  phone: boolean;
  /** Null until the first read ends, or when it failed. */
  panel: StoragePanelResponse | null;
  failed: boolean;
  onRetry: () => void;
  run: {
    kind: StorageJobKind;
    verifyOnly: boolean;
    job: PipelineJobSnapshot | null;
  } | null;
  outcome: StorageOutcome | null;
  busy: string | null;
  error: StorageSheetError | null;
  /** The last bucket check, by name. */
  checked: { name: string; reachable: boolean } | null;
  /** Said after a change, such as where copies stay after switching back. */
  note: string | null;
  onMode: (mode: "local" | "hybrid", bucket?: string) => void;
  onCopy: (verifyOnly: boolean) => void;
  onStop: () => void;
  onFetch: () => void;
  onFree: () => void;
  /**
   * Resolves with the line to show on failure, else null. `use` also switches to
   * it, and `switching` runs once the check has passed and the switch begins.
   */
  onSave: (
    input: BucketInput,
    use: boolean,
    switching: () => void,
  ) => Promise<string | null>;
  onRemove: (name: string) => void;
  onCheck: (name: string) => void;
};

type FormState =
  | { kind: "add"; use: boolean; name?: string }
  | { kind: "replace"; bucket: StorageBucketResponse }
  | null;

function Problems({ error }: { error: StorageSheetError | null }) {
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

function Section({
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

function Help({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <p id={id} className="settings-sheet-help">
      {children}
    </p>
  );
}

function ModeRow({
  label,
  help,
  checked,
  disabled,
  describedBy,
  onSelect,
}: {
  label: string;
  help: string;
  checked: boolean;
  disabled: boolean;
  describedBy?: string;
  onSelect: () => void;
}) {
  const id = useId();
  return (
    <div className="storage-sheet-mode">
      <input
        type="radio"
        id={id}
        name="storage-mode"
        checked={checked}
        disabled={disabled}
        aria-describedby={[`${id}-help`, describedBy].filter(Boolean).join(" ")}
        onChange={onSelect}
      />
      <span>
        <label htmlFor={id}>{label}</label>
        <Help id={`${id}-help`}>{help}</Help>
      </span>
    </div>
  );
}

function WhereSection({
  panel,
  jobOpen,
  busy,
  note,
  error,
  form,
  setForm,
  onMode,
}: {
  panel: StoragePanelResponse;
  jobOpen: boolean;
  busy: string | null;
  note: string | null;
  error: StorageSheetError | null;
  form: FormState;
  setForm: (form: FormState) => void;
  onMode: StorageSheetProps["onMode"];
}) {
  const reasonId = useId();
  const selectId = useId();
  const { status, buckets } = panel;
  const inBucket = usesBucket(panel);
  const connecting = form?.kind === "add" && form.use;
  const away = status.files.cloud_only.count;
  const blocked = jobOpen
    ? JOB_OPEN
    : away > 0
      ? `Get ${away} ${plural(away, "original")} back first.`
      : null;
  const frozen = jobOpen || busy !== null;
  const bucket = status.byo_profile ?? buckets[0]?.name;
  const known = buckets.some((b) => b.name === status.byo_profile);
  const noneToUse = !inBucket && !bucket && !panel.can_manage_keys;
  return (
    <Section label="Where originals are kept">
      <ModeRow
        label={HERE_LABEL}
        help={HERE_HELP}
        checked={status.stored_mode === "local" && !connecting}
        disabled={frozen || (inBucket && away > 0)}
        describedBy={blocked ? reasonId : undefined}
        onSelect={() => {
          setForm(null);
          if (status.stored_mode !== "local") onMode("local");
        }}
      />
      <ModeRow
        label={BUCKET_LABEL}
        help={`A checked copy goes to ${(inBucket && status.byo_profile) || bucket || "your bucket"} when you press Copy now. Originals stay here until you free up space.`}
        checked={inBucket || connecting}
        disabled={frozen || noneToUse}
        describedBy={blocked || noneToUse ? reasonId : undefined}
        onSelect={() => {
          if (inBucket) return setForm(null);
          if (bucket) onMode("hybrid", bucket);
          else setForm({ kind: "add", use: true });
        }}
      />
      {inBucket && buckets.length > (known ? 1 : 0) ? (
        <div className="storage-sheet-select">
          <label htmlFor={selectId}>Bucket</label>
          <select
            id={selectId}
            value={status.byo_profile ?? ""}
            disabled={frozen || away > 0}
            aria-describedby={blocked ? reasonId : undefined}
            onChange={(e) => onMode("hybrid", e.target.value)}
          >
            {known ? null : (
              <option value={status.byo_profile ?? ""}>
                {status.byo_profile} (not connected)
              </option>
            )}
            {buckets.map((b) => (
              <option key={b.name} value={b.name}>
                {b.name}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {blocked || noneToUse ? (
        <Help id={reasonId}>{blocked ?? CONNECT_ELSEWHERE_FIRST}</Help>
      ) : null}
      {note ? (
        <p className="settings-sheet-help" role="status">
          {note}
        </p>
      ) : null}
      <Problems error={error} />
    </Section>
  );
}

/** Why the project cannot use its bucket here, and what to do about it. */
function ReasonNotice({
  panel,
  onRetry,
  onConnect,
}: {
  panel: StoragePanelResponse;
  onRetry: () => void;
  onConnect: (name: string) => void;
}) {
  const { reason, byo_profile } = panel.status;
  const unsupported = unsupportedStorage(panel);
  const code = panel.secrets_file ? "storage_secrets_not_private" : reason;
  const text =
    unsupported ??
    (code
      ? storageCodeCopy(code, {
          bucket: byo_profile,
          secretsFile: panel.secrets_file,
        })
      : null);
  if (!text) return null;
  return (
    <div className="storage-sheet-section" role="status">
      <p className="storage-sheet-warning">{text}</p>
      {panel.secrets_file ? (
        <div className="storage-sheet-actions">
          <Button onClick={onRetry}>Check again</Button>
        </div>
      ) : reason === "storage_profile_missing" && panel.can_manage_keys ? (
        <div className="storage-sheet-actions">
          <Button onClick={() => onConnect(byo_profile ?? "")}>
            Connect a bucket
          </Button>
        </div>
      ) : null}
    </div>
  );
}

/** How the last job of a section ended. */
function Ending({ outcome }: { outcome: StorageOutcome }) {
  return outcome.failed ? (
    <InlineError message={outcome.text} />
  ) : (
    <p className="settings-sheet-help" role="status">
      {outcome.text}
    </p>
  );
}

/** A running job's line. Its byte count moves all the time, so only the rest is announced. */
function RunLine({ text }: { text: string }) {
  return (
    <>
      <p className="storage-sheet-line">{text}</p>
      <span className="sr-only" role="status">
        {jobPhaseLine(text)}
      </span>
    </>
  );
}

function CopiesSection({
  panel,
  run,
  outcome,
  busy,
  error,
  onCopy,
  onStop,
}: Pick<
  StorageSheetProps,
  "run" | "outcome" | "busy" | "error" | "onCopy" | "onStop"
> & { panel: StoragePanelResponse }) {
  const { files, byo_profile } = panel.status;
  const view = copiesView(files);
  const copying = run?.kind === "storage_sync";
  const percent = pipelineProgressPercent(run?.job);
  const checking = copying && run.verifyOnly;
  const blocked = panel.other_copy
    ? storageCodeCopy("storage_copy_elsewhere", { episode: panel.other_copy })
    : panel.recording_open
      ? storageCodeCopy("storage_recording_open")
      : undefined;
  const { note, describedBy } = useDisabledReasonNote(
    blocked,
    "settings-sheet-help",
  );
  return (
    <Section label="Copies">
      {copying ? (
        <>
          <RunLine
            text={
              run.job?.message ?? `Starting the ${checking ? "check" : "copy"}…`
            }
          />
          <span
            className="storage-sheet-bar"
            role="progressbar"
            aria-label={checking ? "Check progress" : "Copy progress"}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent ?? undefined}
          >
            <span
              className="storage-sheet-fill"
              style={{ inlineSize: `${percent ?? 0}%` }}
            />
          </span>
          <div className="storage-sheet-actions">
            <Button onClick={onStop}>Stop</Button>
          </div>
        </>
      ) : (
        <>
          <p className="storage-sheet-line">{view.line}</p>
          {panel.problems.length > 0 ? (
            <ul className="storage-sheet-names">
              {panel.problems
                .filter((p) => p.state === "failed")
                .map((p) => (
                  <li key={p.name}>
                    {p.name}: {fileReason(p.code)}
                  </li>
                ))}
            </ul>
          ) : null}
          {view.action ? (
            <div className="storage-sheet-actions">
              <Button
                variant={view.action.verifyOnly ? "default" : "primary"}
                disabledReason={
                  blocked ??
                  (run ? JOB_OPEN : busy !== null ? "Working." : undefined)
                }
                {...describedBy}
                onClick={() => onCopy(view.action?.verifyOnly ?? false)}
              >
                {view.action.label}
              </Button>
            </div>
          ) : null}
          {note}
        </>
      )}
      {!copying && outcome?.kind === "storage_sync" ? (
        <Ending outcome={outcome} />
      ) : null}
      {copyNotes(files, byo_profile ?? "the bucket").map((text) => (
        <Help key={text}>{text}</Help>
      ))}
      <Problems error={error} />
    </Section>
  );
}

function SpaceSection({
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
  const confirm = asking && !run ? free?.confirm : null;
  const sectionRef = useRef<HTMLElement>(null);
  const askRef = useRef<HTMLButtonElement>(null);
  const kept = useRef(false);
  useEffect(() => {
    if (confirm || !kept.current) return;
    kept.current = false;
    askRef.current?.focus();
  }, [confirm]);
  const waiting = run ? JOB_OPEN : busy !== null ? "Working." : undefined;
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

function BucketRow({
  bucket,
  canManage,
  busy,
  checked,
  confirming,
  removeBlocked,
  onCheck,
  onReplace,
  onAskRemove,
  onKeep,
  onRemove,
}: {
  bucket: StorageBucketResponse;
  canManage: boolean;
  busy: string | null;
  checked: StorageSheetProps["checked"];
  confirming: boolean;
  /** Why the bucket has to stay for now. */
  removeBlocked?: string;
  onCheck: () => void;
  onReplace: () => void;
  onAskRemove: () => void;
  onKeep: () => void;
  onRemove: () => void;
}) {
  const checking = busy === `check:${bucket.name}`;
  const working = busy !== null ? "Working." : undefined;
  const { note, describedBy } = useDisabledReasonNote(
    canManage ? removeBlocked : undefined,
    "settings-sheet-help",
  );
  return (
    <li className="storage-sheet-bucket">
      <strong>{bucket.name}</strong>
      <span className="settings-sheet-help">
        {bucket.bucket} · {endpointHost(bucket.endpoint_url)}
      </span>
      {confirming ? (
        <InlineConfirm
          prompt={`Remove ${bucket.name}? Its key is deleted from this computer. Files in the bucket stay, and episodes that use it stop copying.`}
          keepLabel="Keep"
          actionLabel="Remove"
          onKeep={onKeep}
          onConfirm={onRemove}
        />
      ) : (
        <div className="storage-sheet-actions">
          <Button
            disabledReason={working}
            aria-busy={checking || undefined}
            aria-label={`Check connection to ${bucket.name}`}
            onClick={onCheck}
          >
            {checking ? "Checking…" : "Check connection"}
          </Button>
          {canManage ? (
            <>
              <Button
                disabledReason={working}
                aria-label={`Replace key for ${bucket.name}`}
                onClick={onReplace}
              >
                Replace key
              </Button>
              <Button
                disabledReason={removeBlocked ?? working}
                {...describedBy}
                aria-label={`Remove ${bucket.name}`}
                onClick={onAskRemove}
              >
                Remove
              </Button>
            </>
          ) : null}
        </div>
      )}
      {confirming ? null : note}
      {checked?.name === bucket.name ? (
        checked.reachable ? (
          <p className="settings-sheet-help" role="status">
            Connected to {bucket.name}.
          </p>
        ) : (
          <InlineError
            message={storageCodeCopy("storage_check_failed", {
              bucket: bucket.name,
            })}
          />
        )
      ) : null}
    </li>
  );
}

function BucketsSection({
  panel,
  run,
  busy,
  checked,
  error,
  form,
  setForm,
  onSave,
  onCheck,
  onRemove,
}: Pick<
  StorageSheetProps,
  "run" | "busy" | "checked" | "error" | "onSave" | "onCheck" | "onRemove"
> & {
  panel: StoragePanelResponse;
  form: FormState;
  setForm: (form: FormState) => void;
}) {
  const [confirming, setConfirming] = useState<string | null>(null);
  const connectRef = useRef<HTMLButtonElement>(null);
  const hadForm = useRef(false);
  useEffect(() => {
    if (hadForm.current && !form) connectRef.current?.focus();
    hadForm.current = form !== null;
  }, [form]);
  const { buckets, can_manage_keys: canManage } = panel;
  const away = panel.status.files.cloud_only.count;
  const removeBlocked = (name: string) => {
    if (run) return JOB_OPEN;
    if (panel.other_copy) {
      return storageCodeCopy("storage_copy_elsewhere", {
        episode: panel.other_copy,
      });
    }
    return name === panel.status.byo_profile && away > 0
      ? `Get ${away} ${plural(away, "original")} back first.`
      : undefined;
  };
  return (
    <Section label="Your buckets">
      {buckets.length === 0 && !form ? <Help>{EMPTY_BUCKETS}</Help> : null}
      {buckets.length > 0 ? (
        <ul className="storage-sheet-buckets">
          {buckets.map((bucket) => (
            <BucketRow
              key={bucket.name}
              bucket={bucket}
              canManage={canManage}
              busy={busy}
              checked={checked}
              confirming={confirming === bucket.name}
              removeBlocked={removeBlocked(bucket.name)}
              onCheck={() => onCheck(bucket.name)}
              onReplace={() => setForm({ kind: "replace", bucket })}
              onAskRemove={() => setConfirming(bucket.name)}
              onKeep={() => setConfirming(null)}
              onRemove={() => {
                setConfirming(null);
                onRemove(bucket.name);
              }}
            />
          ))}
        </ul>
      ) : null}
      <Problems error={error} />
      {!canManage ? (
        <Help>{KEYS_ELSEWHERE}</Help>
      ) : form ? (
        <BucketForm
          key={form.kind === "replace" ? form.bucket.name : "add"}
          replacing={form.kind === "replace" ? form.bucket : undefined}
          initialName={form.kind === "add" ? form.name : undefined}
          onSave={(input, switching) =>
            onSave(input, form.kind === "add" && form.use, switching)
          }
          onCancel={() => setForm(null)}
        />
      ) : (
        <div className="storage-sheet-actions">
          <Button
            ref={connectRef}
            onClick={() => setForm({ kind: "add", use: false })}
          >
            Connect a bucket
          </Button>
        </div>
      )}
    </Section>
  );
}

function StorageBody(props: StorageSheetProps) {
  const { panel, failed, run, error, onRetry } = props;
  const [form, setForm] = useState<FormState>(null);
  const at = (section: StorageSection) =>
    error?.section === section ? error : null;
  if (failed) {
    return (
      <div className="storage-sheet-body">
        <InlineError message={SUMMARY_FAILED} />
        <div className="storage-sheet-actions">
          <Button onClick={onRetry}>Retry</Button>
        </div>
      </div>
    );
  }
  if (!panel) {
    return (
      <div className="storage-sheet-body">
        <Help>Reading this episode's storage…</Help>
      </div>
    );
  }
  const bucketUsable = panel.status.effective_mode === "hybrid";
  return (
    <div className="storage-sheet-body">
      <ReasonNotice
        panel={panel}
        onRetry={onRetry}
        onConnect={(name) => setForm({ kind: "add", use: false, name })}
      />
      <WhereSection
        panel={panel}
        jobOpen={run !== null}
        busy={props.busy}
        note={props.note}
        error={at("where")}
        form={form}
        setForm={setForm}
        onMode={props.onMode}
      />
      {bucketUsable ? (
        <CopiesSection {...props} panel={panel} error={at("copies")} />
      ) : null}
      <SpaceSection {...props} panel={panel} error={at("space")} />
      <BucketsSection
        {...props}
        panel={panel}
        error={at("buckets")}
        form={form}
        setForm={setForm}
      />
    </div>
  );
}

/**
 * Where this episode's originals are kept: the two choices, copying to the
 * bucket, getting originals back, and this computer's buckets. A side sheet on
 * desktop and tablet, a full-height bottom sheet on the phone.
 */
export function StorageSheet(props: StorageSheetProps) {
  return (
    <Sheet
      form={props.phone ? "bottom" : "end"}
      open={props.open}
      onClose={props.onClose}
      title={STORAGE_TITLE}
      detent="full"
      panelClassName={
        props.phone ? "storage-sheet storage-sheet-phone" : "storage-sheet"
      }
    >
      {props.open ? <StorageBody {...props} /> : null}
    </Sheet>
  );
}
