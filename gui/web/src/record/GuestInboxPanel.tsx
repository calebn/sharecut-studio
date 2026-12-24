/** The guest inbox's consent card and its rows, from props alone. */

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "../ui";
import type { InboxItem } from "./inbox/inbox";
import { WAV_HEADER_LEN } from "./inbox/wire";
import { formatMegabytes, rowLabel } from "./inboxSurface";

export type ConsentRequest = {
  /** The link the disclosure on screen is for. */
  linkKey: string;
  keysChanged: boolean;
  disclosure: string;
};

function ConsentCard({
  request,
  onAccept,
}: {
  request: ConsentRequest;
  onAccept: (linkKey: string) => Promise<void>;
}) {
  const headingId = useId();
  const textId = useId();
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const accept = async () => {
    setBusy(true);
    setFailed(false);
    try {
      await onAccept(request.linkKey);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="sys-recovery-consent" aria-labelledby={headingId}>
      <h2 id={headingId} className="sys-recovery-inbox-title">
        Send without waiting for the host
      </h2>
      {request.keysChanged ? (
        <p className="sys-recovery-inbox-note sys-tone-danger">
          This link is not the one you agreed to before. Check with the host
          that they sent it.
        </p>
      ) : null}
      <p id={textId} className="sys-recovery-inbox-note">
        {request.disclosure}
      </p>
      <p className="sys-recovery-inbox-note">
        Or keep this tab open and wait for the host.
      </p>
      {failed ? (
        <p className="sys-recovery-feedback sys-tone-danger" role="alert">
          Couldn't save your choice. Try again.
        </p>
      ) : null}
      <Button
        variant="primary"
        onClick={() => void accept()}
        aria-describedby={textId}
        disabledReason={busy ? "Saving your choice" : undefined}
      >
        Send to temporary storage
      </Button>
    </section>
  );
}

function Row({
  row,
  label,
  onSendAgain,
}: {
  row: InboxItem;
  label: string;
  onSendAgain: (attemptId: string) => Promise<void>;
}) {
  const { receipt, attemptId, wavByteLength } = row;
  const total = wavByteLength - WAV_HEADER_LEN;
  const moving =
    (receipt.phase === "uploading" || receipt.phase === "paused") &&
    receipt.bytesStaged > 0 &&
    total > 0;
  return (
    <li className="sys-recovery-row">
      <span className="sys-recovery-row-name">{label}</span>
      <span>{receipt.text}</span>
      {receipt.hint ? (
        <span className="sys-recovery-inbox-note">{receipt.hint}</span>
      ) : null}
      {moving ? (
        <>
          <span className="sys-recovery-inbox-note">
            {formatMegabytes(receipt.bytesStaged)} of {formatMegabytes(total)}{" "}
            MB
          </span>
          <progress
            className="sys-recovery-progress"
            max={total}
            value={receipt.bytesStaged}
            aria-label={`${label} upload progress`}
          />
        </>
      ) : null}
      {receipt.offersRetry && attemptId ? (
        <Button
          variant="default"
          aria-label={`Send again, ${label}`}
          onClick={() => void onSendAgain(attemptId).catch(() => undefined)}
        >
          Send again
        </Button>
      ) : null}
    </li>
  );
}

export type GuestInboxPanelProps = {
  consent: ConsentRequest | null;
  rows: readonly InboxItem[];
  onAccept: (linkKey: string) => Promise<void>;
  onSendAgain: (attemptId: string) => Promise<void>;
};

export function GuestInboxPanel({
  consent,
  rows,
  onAccept,
  onSendAgain,
}: GuestInboxPanelProps) {
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const [accepted, setAccepted] = useState(false);
  const focusNext = useRef(false);
  const showRows = rows.length > 0 || accepted;

  /* The card goes away with its button: focus moves to what it started. */
  useEffect(() => {
    if (!focusNext.current || consent || !heading.current) return;
    focusNext.current = false;
    heading.current.focus();
  });

  const accept = async (linkKey: string) => {
    focusNext.current = true;
    try {
      await onAccept(linkKey);
      setAccepted(true);
    } catch (error) {
      focusNext.current = false;
      throw error;
    }
  };

  if (!consent && !showRows) return null;
  return (
    <div className="sys-recovery-inbox">
      {consent ? (
        <ConsentCard
          key={consent.linkKey}
          request={consent}
          onAccept={accept}
        />
      ) : null}
      {showRows ? (
        <section aria-labelledby={headingId}>
          <h2
            id={headingId}
            ref={heading}
            tabIndex={-1}
            className="sys-recovery-inbox-title"
          >
            Recordings on this link
          </h2>
          <ul className="sys-recovery-rows">
            {rows.map((row) => (
              <Row
                key={`${row.segmentKey}:${row.attemptId}`}
                row={row}
                label={rowLabel(row, rows)}
                onSendAgain={onSendAgain}
              />
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
