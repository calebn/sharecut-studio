import { type ButtonHTMLAttributes, forwardRef, type ReactNode } from "react";
import { type DisabledReasonProps, unavailableReason } from "./disabledReason";
import { type TipSpec, tip, tipUnless } from "./tip";

export type ButtonVariant = "default" | "primary" | "danger" | "link";

type Props = Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "disabled" | "title"
> &
  DisabledReasonProps & {
    variant?: ButtonVariant;
    tip?: TipSpec;
    children: ReactNode;
  };

function classForVariant(variant: ButtonVariant): string {
  if (variant === "link") {
    return "ui-control linkish";
  }
  if (variant === "primary") {
    return "ui-control modifier-action primary";
  }
  if (variant === "danger") {
    return "ui-control modifier-action danger";
  }
  return "ui-control modifier-action";
}

export const Button = forwardRef<HTMLButtonElement, Props>(function Button(
  {
    variant = "default",
    className,
    type = "button",
    disabledReason,
    tip: tipProp,
    children,
    ...rest
  },
  ref,
) {
  const base = classForVariant(variant);
  const reason = unavailableReason(disabledReason);
  return (
    <button
      ref={ref}
      type={type}
      className={className ? `${base} ${className}` : base}
      {...rest}
      {...(reason === undefined ? {} : { disabled: true })}
      {...(reason === undefined
        ? tip(tipProp, rest)
        : tipUnless(
            reason,
            typeof children === "string" ? children : undefined,
            rest,
          ))}
    >
      {children}
    </button>
  );
});
