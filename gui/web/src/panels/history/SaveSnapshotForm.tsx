import { type FormEvent, useLayoutEffect, useRef, useState } from "react";
import { Button, Field } from "../../ui";
import { BUSY_REASON, selfWait } from "../../ui/disabledReason";
import { cleanName, freeSnapshotName, nameTaken } from "./snapshotNames";

const NAME_MAX = 80;

export function SaveSnapshotForm({
  initialName,
  taken,
  except,
  label,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  initialName: string;
  taken: readonly string[];
  except?: string;
  label: string;
  submitLabel: string;
  onSubmit: (name: string) => void | Promise<void>;
  onCancel: () => void;
}) {
  const [name, setName] = useState(initialName);
  const [sending, setSending] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);
  const clean = cleanName(name);
  const clash = clean !== "" && nameTaken(clean, taken, except);
  const reason =
    clean === ""
      ? "Name the snapshot first."
      : clash
        ? `Already used. Try "${freeSnapshotName(clean, taken)}".`
        : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (reason !== undefined || sending) return;
    setSending(true);
    void Promise.resolve(onSubmit(clean)).finally(() => setSending(false));
  };
  return (
    <form className="history-snapshot-form" onSubmit={submit}>
      <Field label={label} error={clash ? reason : null}>
        {(control) => (
          <input
            {...control}
            ref={inputRef}
            className="ui-control"
            value={name}
            maxLength={NAME_MAX}
            onChange={(event) => setName(event.target.value)}
          />
        )}
      </Field>
      <div className="history-snapshot-form-actions">
        <Button
          type="submit"
          variant="primary"
          disabledReason={
            reason ?? (sending ? selfWait(BUSY_REASON) : undefined)
          }
        >
          {submitLabel}
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}
