import { type ReactNode, type RefObject, useLayoutEffect, useRef } from "react";
import { Button } from "../ui";
import { isOff } from "../utils/isOff";

type Step = {
  readonly label: string;
  /** Why it can go no further. */
  readonly limit: string | undefined;
  readonly step: () => void;
};

/** Two buttons that step a value. One that reaches its limit gives the focus to the other. */
export function StepPair({
  less,
  more,
  children,
}: {
  readonly less: Step;
  readonly more: Step;
  readonly children?: ReactNode;
}) {
  const lessRef = useRef<HTMLButtonElement>(null);
  const moreRef = useRef<HTMLButtonElement>(null);
  const steppedRef = useRef<HTMLButtonElement | null>(null);
  useLayoutEffect(() => {
    const stepped = steppedRef.current;
    steppedRef.current = null;
    if (!stepped || !isOff(stepped)) return;
    const active = document.activeElement;
    if (active !== stepped && active !== document.body) return;
    (stepped === lessRef.current ? moreRef : lessRef).current?.focus();
  });
  const button = (
    { label, limit, step }: Step,
    ref: RefObject<HTMLButtonElement | null>,
  ) => (
    <Button
      ref={ref}
      disabledReason={limit}
      onClick={() => {
        steppedRef.current = ref.current;
        step();
      }}
    >
      {label}
    </Button>
  );
  return (
    <>
      {button(less, lessRef)}
      {children}
      {button(more, moreRef)}
    </>
  );
}
