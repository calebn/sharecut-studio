import { type FormEvent, useEffect, useRef, useState } from "react";
import { Button, Field, InlineError } from "../ui";
import { selfWait } from "../ui/disabledReason";
import {
  type BucketInput,
  regionFor,
  type StorageBucketResponse,
} from "./storageModel";

const SECRET_HINT =
  "Saved in a private file on this computer. ShareCut never shows it again.";
const REGION_HINT =
  "auto is for Cloudflare R2. Others name a region, such as us-east-1.";
const NOT_ENCRYPTED = "This address isn't encrypted.";

type Props = {
  /** Replacing the key of this bucket; its address stays. */
  replacing?: StorageBucketResponse;
  initialName?: string;
  /** Resolves with the line to show when the check or save fails, else null. */
  onSave: (input: BucketInput, switching: () => void) => Promise<string | null>;
  onCancel: () => void;
};

/**
 * Connect a bucket, or give one a new key. The key stays in its two inputs: it
 * is read once on submit, and cleared on success and when the form goes away.
 * A failed check keeps the form filled.
 */
export function BucketForm({
  replacing,
  initialName = "",
  onSave,
  onCancel,
}: Props) {
  const [endpoint, setEndpoint] = useState(replacing?.endpoint_url ?? "");
  const [bucket, setBucket] = useState(replacing?.bucket ?? "");
  const [typedRegion, setRegion] = useState(replacing?.region ?? null);
  const region = typedRegion ?? regionFor(endpoint);
  const [typedName, setTypedName] = useState<string | null>(
    replacing?.name ?? (initialName || null),
  );
  const name = typedName ?? bucket.toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
  const [waiting, setWaiting] = useState<"check" | "switch" | null>(null);
  const checking = waiting !== null;
  const [error, setError] = useState<string | null>(null);
  const keyId = useRef<HTMLInputElement>(null);
  const secret = useRef<HTMLInputElement>(null);
  const first = useRef<HTMLInputElement>(null);

  useEffect(() => {
    (replacing ? keyId : first).current?.focus();
    const inputs = [keyId.current, secret.current];
    return () => {
      for (const input of inputs) if (input) input.value = "";
    };
  }, [replacing]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (checking) return;
    setWaiting("check");
    setError(null);
    const failure = await onSave(
      {
        name,
        endpoint_url: endpoint,
        region,
        bucket,
        access_key_id: keyId.current?.value ?? "",
        secret_access_key: secret.current?.value ?? "",
        replace: replacing !== undefined,
      },
      () => setWaiting("switch"),
    );
    if (failure === null) {
      for (const input of [keyId.current, secret.current]) {
        if (input) input.value = "";
      }
      onCancel();
      return;
    }
    setError(failure);
    setWaiting(null);
  };

  return (
    <form
      className="storage-sheet-form"
      aria-label={
        replacing ? `Replace the key of ${replacing.name}` : "Connect a bucket"
      }
      autoComplete="off"
      onSubmit={(event) => void submit(event)}
    >
      {replacing ? null : (
        <>
          <Field
            label="Endpoint"
            hint={
              endpoint.trim().startsWith("http://") ? NOT_ENCRYPTED : undefined
            }
            hintLive
          >
            {(control) => (
              <input
                {...control}
                ref={first}
                type="url"
                inputMode="url"
                required
                spellCheck={false}
                autoCapitalize="none"
                placeholder="https://…"
                value={endpoint}
                onChange={(e) => setEndpoint(e.target.value)}
              />
            )}
          </Field>
          <Field label="Bucket">
            {(control) => (
              <input
                {...control}
                required
                spellCheck={false}
                autoCapitalize="none"
                value={bucket}
                onChange={(e) => setBucket(e.target.value)}
              />
            )}
          </Field>
          <Field label="Region" hint={REGION_HINT}>
            {(control) => (
              <input
                {...control}
                required
                spellCheck={false}
                autoCapitalize="none"
                value={region}
                onChange={(e) => setRegion(e.target.value)}
              />
            )}
          </Field>
        </>
      )}
      <Field label="Access key ID">
        {(control) => (
          <input
            {...control}
            ref={keyId}
            required
            autoComplete="off"
            spellCheck={false}
            autoCapitalize="none"
          />
        )}
      </Field>
      <Field label="Secret access key" hint={SECRET_HINT}>
        {(control) => (
          <input
            {...control}
            ref={secret}
            type="password"
            required
            autoComplete="off"
          />
        )}
      </Field>
      {replacing ? null : (
        <Field label="Name" hint="Lowercase letters, digits, - and _">
          {(control) => (
            <input
              {...control}
              required
              pattern="[a-z0-9][a-z0-9_\-]{0,63}"
              spellCheck={false}
              autoCapitalize="none"
              value={name}
              onChange={(e) => setTypedName(e.target.value)}
            />
          )}
        </Field>
      )}
      <InlineError message={error} />
      {checking ? (
        <p className="settings-sheet-help" role="status">
          {waiting === "switch"
            ? "Switching to your bucket…"
            : "Checking the bucket…"}
        </p>
      ) : null}
      <div className="storage-sheet-actions">
        <Button
          disabledReason={checking ? "Checking." : undefined}
          onClick={onCancel}
        >
          Cancel
        </Button>
        <Button
          type="submit"
          variant="primary"
          disabledReason={checking ? selfWait("Checking.") : undefined}
          aria-busy={checking || undefined}
        >
          {replacing ? "Replace key" : "Connect"}
        </Button>
      </div>
    </form>
  );
}
