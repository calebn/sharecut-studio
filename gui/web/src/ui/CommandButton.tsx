import {
  type ButtonHTMLAttributes,
  type MouseEvent,
  type ReactNode,
  type Ref,
} from "react";
import { Button, type ButtonVariant } from "./Button";
import { type DisabledReasonProps, unavailableReason } from "./disabledReason";
import { type TipSpec, tip } from "./tip";
import { useCommand } from "./useCommand";

type WhenGate =
  | { respectWhen?: false; whenReason?: never }
  | {
      /** Disable when the command's keyboard `when` fails. Pointer default skips it. */
      respectWhen: true;
      /** What the person reads when the `when` gate holds the command back. */
      whenReason: string;
    };

type BaseProps = {
  commandId: string;
  args?: Record<string, unknown>;
  children?: ReactNode;
  ref?: Ref<HTMLButtonElement>;
  tip?: TipSpec;
} & Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "children" | "disabled" | "title"
> &
  DisabledReasonProps &
  WhenGate;

export type CommandButtonProps = BaseProps & {
  /** Plain button for domain chrome (play-btn, transport-icon-btn). */
  bare?: boolean;
  /** Show the command's declared `shortLabel` when there are no children. */
  short?: boolean;
  variant?: ButtonVariant;
};

/**
 * Pointer bridge to the command bus. Does not register key listeners.
 */
export function CommandButton({
  commandId,
  args,
  respectWhen = false,
  whenReason,
  children,
  disabledReason,
  onClick,
  bare = false,
  short = false,
  variant = "default",
  className,
  tip: tipProp,
  ...rest
}: CommandButtonProps) {
  const { run, enabled, label, shortLabel } = useCommand(commandId);
  const reason = unavailableReason(
    disabledReason ?? (respectWhen && !enabled ? whenReason : undefined),
  );
  const isDisabled = reason !== undefined;

  const handleClick = (e: MouseEvent<HTMLButtonElement>) => {
    if (isDisabled) {
      e.preventDefault();
      return;
    }
    onClick?.(e);
    if (e.defaultPrevented) {
      return;
    }
    void run(args, { skipWhen: !respectWhen });
  };

  const content = children ?? (short ? shortLabel : label);

  if (bare) {
    const bareClass = className ? `ui-control ${className}` : "ui-control";
    return (
      <button
        type="button"
        {...rest}
        {...(isDisabled ? { disabled: true } : {})}
        {...tip(reason ?? tipProp, rest)}
        className={bareClass}
        onClick={handleClick}
      >
        {content}
      </button>
    );
  }

  return (
    <Button
      variant={variant}
      className={className}
      {...rest}
      disabledReason={reason}
      tip={tipProp}
      onClick={handleClick}
    >
      {content}
    </Button>
  );
}
