import type {
  ButtonHTMLAttributes,
  KeyboardEvent,
  ReactNode,
  Ref,
} from "react";

type TabListProps = {
  label: string;
  className?: string;
  children: ReactNode;
};

const TAB_SELECTOR = '[role="tab"]:not([aria-disabled="true"]):not(:disabled)';

export function horizontalStop(
  key: string,
  from: number,
  count: number,
): number | null {
  if (key === "ArrowRight") return (from + 1) % count;
  if (key === "ArrowLeft") return (from - 1 + count) % count;
  if (key === "Home") return 0;
  return key === "End" ? count - 1 : null;
}

/**
 * Container for `Tab`s: `role="tablist"` with Left, Right, Home and End
 * moving focus to a tab and selecting it. Tab order is one stop (the selected
 * tab), so the panel's controls are the next stop.
 */
export function TabList({ label, className, children }: TabListProps) {
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const tabs = [
      ...event.currentTarget.querySelectorAll<HTMLElement>(TAB_SELECTOR),
    ];
    const from = tabs.findIndex((tab) => tab === document.activeElement);
    if (from < 0) return;
    const to = horizontalStop(event.key, from, tabs.length);
    if (to === null) return;
    event.preventDefault();
    tabs[to]!.focus();
    tabs[to]!.click();
  };
  return (
    <div
      role="tablist"
      aria-label={label}
      className={className}
      tabIndex={-1}
      onFocus={(event) => {
        if (event.target !== event.currentTarget) return;
        const tabs = [
          ...event.currentTarget.querySelectorAll<HTMLElement>(TAB_SELECTOR),
        ];
        const selected = tabs.find(
          (tab) => tab.getAttribute("aria-selected") === "true",
        );
        (selected ?? tabs[0])?.focus({ preventScroll: true });
      }}
      onKeyDown={onKeyDown}
    >
      {children}
    </div>
  );
}

type TabProps = Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "role" | "aria-selected" | "tabIndex" | "type"
> & {
  selected: boolean;
  tabStop?: boolean;
  panelId: string;
  ref?: Ref<HTMLButtonElement>;
  children: ReactNode;
};

export function Tab({
  selected,
  tabStop = selected,
  panelId,
  className,
  children,
  ...rest
}: TabProps) {
  const classes = [
    "ui-control",
    "ui-control--quiet",
    selected ? "active" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <button
      type="button"
      role="tab"
      data-ui-kind="tab"
      aria-selected={selected}
      aria-controls={panelId}
      tabIndex={tabStop ? 0 : -1}
      className={classes}
      {...rest}
    >
      {children}
    </button>
  );
}
