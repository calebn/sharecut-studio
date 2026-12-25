import type { ReactNode } from "react";
import { announceFailure } from "../commands/refusal";
import { ariaKeyShortcutsFor, displayShortcutFor } from "../keymap/registry";
import { MenuItem } from "./Menu";
import type { TipSpec } from "./tip";
import { useCommand } from "./useCommand";

type Props = {
  commandId: string;
  args?: Record<string, unknown>;
  respectWhen?: boolean;
  children?: ReactNode;
  /** Show the command's declared `shortLabel` when there are no children. */
  short?: boolean;
  className?: string;
  tip?: TipSpec;
  /** Called after clicking (e.g. close menu). */
  onSelect?: () => void;
  /**
   * Hover/focus highlight hooks. These do not fire leave/blur when the menu
   * unmounts (select, Escape, outside click). Callers must clear highlight
   * state on menu close (`onOpenChange(false)` / `closeMenu`).
   */
  onPointerEnter?: () => void;
  onPointerLeave?: () => void;
  onFocus?: () => void;
  onBlur?: () => void;
  /** Show the command's keyboard shortcut (default true when one exists). */
  showShortcut?: boolean;
};

/** Menu item that runs a catalog command then optional onSelect. */
export function CommandMenuItem({
  commandId,
  args,
  respectWhen = false,
  children,
  short = false,
  className,
  tip,
  onSelect,
  onPointerEnter,
  onPointerLeave,
  onFocus,
  onBlur,
  showShortcut = true,
}: Props) {
  const { run, enabled, whenReason, label, shortLabel } = useCommand(commandId);
  const disabledReason = respectWhen && !enabled ? whenReason : undefined;
  const shortcut = showShortcut ? displayShortcutFor(commandId) : undefined;
  const keyShortcuts = showShortcut
    ? ariaKeyShortcutsFor(commandId)
    : undefined;

  return (
    <MenuItem
      className={className}
      tip={tip}
      disabledReason={disabledReason}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onFocus={onFocus}
      onBlur={onBlur}
      shortcut={shortcut}
      keyShortcuts={keyShortcuts}
      onSelect={() => {
        onSelect?.();
        run(args, { skipWhen: !respectWhen }).catch((error: unknown) =>
          announceFailure(label, error),
        );
      }}
    >
      {children ?? (short ? shortLabel : label)}
    </MenuItem>
  );
}
