import { Children, isValidElement, type ReactNode, useRef } from "react";
import { useFocusRescue } from "./useFocusRescue";
import { useRovingRows } from "./useRovingRows";

type StatusListProps = {
  /** Names the list for assistive tech: "Getting ready". */
  label: string;
  /** StatusRow elements. Each sits in its own list item. */
  children: ReactNode;
  /** Wraps the list in a `nav` that takes the label, for rows that open what they name. */
  as?: "nav";
  /**
   * Roving tabindex over the rows' row controls (↑ ↓ Home End). Changing it
   * hands the tab stop back to the current row.
   */
  roving?: { openKey: unknown };
};

/**
 * A list of Status rows. The rows are divs, so each gets the `li`; the state
 * is named inside each row by its glyph, and a row's own button is its one
 * tab stop, so the list adds no key handling. When the button a row acted on
 * goes away with the new state, focus moves to the row's toggle, or to the row
 * itself, instead of falling to the page. When the row itself goes, it moves to
 * the nearest row left, or to the list.
 */
export function StatusList({ label, children, as, roving }: StatusListProps) {
  const list = useRef<HTMLUListElement>(null);
  const keys = useRovingRows(list, roving?.openKey, Boolean(roving));
  useFocusRescue(list, (target) => {
    const items = [...(list.current?.children ?? [])] as HTMLElement[];
    const at = items.findIndex((item) => item.contains(target));
    return () => {
      const near = [...items.slice(at), ...items.slice(0, at).reverse()].find(
        (item) => item.isConnected,
      );
      return (
        near?.querySelector<HTMLElement>(
          ".sys-status-toggle, [data-row-control]",
        ) ??
        near ??
        list.current
      );
    };
  });
  const items = (
    <ul
      ref={list}
      tabIndex={-1}
      className="sys-status-list"
      aria-label={as === "nav" ? undefined : label}
    >
      {Children.toArray(children)
        .filter(isValidElement)
        .map((child) => (
          <li key={child.key} tabIndex={-1} className="sys-status-item">
            {child}
          </li>
        ))}
    </ul>
  );
  const keyed = roving ? (
    <div role="presentation" onKeyDown={keys.keyDown} onBlur={keys.blur}>
      {items}
    </div>
  ) : (
    items
  );
  return as === "nav" ? <nav aria-label={label}>{keyed}</nav> : keyed;
}
