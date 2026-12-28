import { useEffect, useRef, useState } from "react";
import { Button, InlineConfirm } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { toastCopy } from "../../utils/toastCatalog";

/**
 * What a refusal keeps. A removed person's room tone lands only beside a take
 * of theirs that is kept, so with none it stays on disk and is not added.
 */
export const REFUSAL_KEEPS =
  "Audio still uploading or in temporary storage won't be added. Anything already in the episode, or already received from their page, stays, but their room tone is added only if a take of theirs is kept. You can't undo this.";

export type StopAddingAudioProps = {
  /** The removed guest, without "(removed)". */
  name: string;
  audio: "can_refuse" | "refused";
  busy: boolean;
  onStop: () => void;
};

/**
 * A removed guest's row control: accept no more recordings from them, asked twice because it can't be undone.
 */
export function StopAddingAudio({
  name,
  audio,
  busy,
  onStop,
}: StopAddingAudioProps) {
  const [confirming, setConfirming] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const line = useRef<HTMLParagraphElement>(null);
  const asked = useRef(false);
  const returnFocus = useRef(false);

  useEffect(() => {
    if (!confirming && returnFocus.current) {
      returnFocus.current = false;
      button.current?.focus();
    }
  }, [confirming]);

  useEffect(() => {
    if (audio === "refused" && asked.current) {
      asked.current = false;
      line.current?.focus();
    }
  }, [audio]);

  const close = () => {
    returnFocus.current = true;
    setConfirming(false);
  };

  if (audio === "refused") {
    return (
      <p
        ref={line}
        tabIndex={-1}
        className="stage-host-note stage-host-participant-detail"
      >
        {toastCopy("record.stopAddingAudioDone", name)}
      </p>
    );
  }
  if (confirming) {
    return (
      <InlineConfirm
        prompt={`Stop adding recordings from ${name}? ${REFUSAL_KEEPS}`}
        keepLabel="Keep adding"
        actionLabel="Stop adding"
        onKeep={close}
        onConfirm={() => {
          asked.current = true;
          close();
          onStop();
        }}
      />
    );
  }
  return (
    <div className="stage-host-actions stage-host-participant-actions">
      <Button
        ref={button}
        aria-label={`Stop adding recordings from ${name}`}
        aria-busy={busy || undefined}
        disabledReason={busy ? BUSY_REASON : undefined}
        onClick={() => setConfirming(true)}
      >
        Stop adding recordings
      </Button>
    </div>
  );
}
