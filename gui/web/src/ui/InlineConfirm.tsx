import { useEffect, useId, useRef } from "react";
import { registerInlineConfirm } from "../utils/inlineConfirmGate";
import { useStableCallback } from "../utils/useStableCallback";
import { Button } from "./Button";
import { unavailableReason } from "./disabledReason";

type Props = {
  /** Names the target and the consequence, e.g. "Stop this take? What was recorded so far is kept." */
  prompt: string;
  /** Safe choice, shown first and focused on open, e.g. "Keep recording". */
  keepLabel: string;
  /** Destructive choice, e.g. "Stop take". */
  actionLabel: string;
  onKeep: () => void;
  onConfirm: () => void;
  /** Why Keep and the danger action are unavailable; undefined leaves them enabled. */
  disabledReason?: string;
  describedBy?: { "aria-describedby"?: string };
  tone?: "danger" | "primary";
};

/**
 * Two-step confirmation in place of the control that asked for it: the
 * consequence, then Keep (safe, left) and a danger action (right). It never
 * stacks a second dialog over the one it sits in. While it is enabled, Escape
 * in the enclosing dialog calls Keep instead of closing the dialog.
 */
export function InlineConfirm({
  prompt,
  keepLabel,
  actionLabel,
  onKeep,
  onConfirm,
  disabledReason,
  describedBy,
  tone = "danger",
}: Props) {
  const reason = unavailableReason(disabledReason);
  const disabled = reason !== undefined;
  const promptId = useId();
  const keepRef = useRef<HTMLButtonElement>(null);
  const actionRef = useRef<HTMLButtonElement>(null);

  const keep = useStableCallback(onKeep);

  useEffect(() => {
    keepRef.current?.focus();
  }, []);

  const shown = useRef(`${prompt}|${actionLabel}`);
  useEffect(() => {
    const next = `${prompt}|${actionLabel}`;
    if (shown.current === next) {
      return;
    }
    shown.current = next;
    if (document.activeElement === actionRef.current) {
      keepRef.current?.focus();
    }
  }, [prompt, actionLabel]);

  useEffect(() => {
    if (disabled) {
      return;
    }
    return registerInlineConfirm(keep);
  }, [disabled, keep]);

  return (
    <div role="group" aria-labelledby={promptId} className="ui-inline-confirm">
      <p id={promptId} className="ui-inline-confirm-prompt">
        {prompt}
      </p>
      <div className="ui-inline-confirm-actions">
        <Button
          ref={keepRef}
          disabledReason={reason}
          {...describedBy}
          onClick={onKeep}
        >
          {keepLabel}
        </Button>
        <Button
          ref={actionRef}
          variant={tone}
          disabledReason={reason}
          {...describedBy}
          onClick={onConfirm}
        >
          {actionLabel}
        </Button>
      </div>
    </div>
  );
}
