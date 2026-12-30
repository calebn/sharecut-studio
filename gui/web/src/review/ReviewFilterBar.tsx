import type { ReactNode, RefObject } from "react";
import { SystemIcon } from "../system/SystemIcon";
import { iconOf } from "../system/verbDisplay";
import {
  Menu,
  MenuItem,
  MenuSection,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { tip } from "../ui/tip";
import type { ReviewFilter, ReviewSort, SpeakerChip } from "./reviewQueueModel";

type ReviewFilterOption = {
  id: ReviewFilter;
  label: string;
  icon: ReactNode;
};

const FILTERS: readonly ReviewFilterOption[] = [
  { id: "all", label: "All", icon: null },
  {
    id: "suggestions",
    label: "Suggestions",
    icon: <SystemIcon name={iconOf("cut")} size={14} />,
  },
  {
    id: "comments",
    label: "Comments",
    icon: <SystemIcon name={iconOf("comment")} size={14} />,
  },
  {
    id: "checks",
    label: "Checks",
    icon: <SystemIcon name="triangle-alert" size={14} />,
  },
];

export function ReviewFilterBar({
  showFilter,
  filterIds,
  effectiveFilter,
  counts,
  onFilter,
  menuLabel,
  viewOpen,
  onViewOpenChange,
  viewTriggerRef,
  sortable,
  byTime,
  onSort,
  speakerMenu,
  speaker,
  people,
  wordsKnown,
  onSpeaker,
}: {
  showFilter: boolean;
  filterIds: readonly ReviewFilter[];
  effectiveFilter: ReviewFilter;
  counts: Record<ReviewFilter, number | null>;
  onFilter: (filter: ReviewFilter) => void;
  menuLabel: string | null;
  viewOpen: boolean;
  onViewOpenChange: (open: boolean) => void;
  viewTriggerRef: RefObject<HTMLButtonElement | null>;
  sortable: boolean;
  byTime: boolean;
  onSort?: (sort: ReviewSort) => void;
  speakerMenu: boolean;
  speaker: string | null;
  people: readonly SpeakerChip[];
  wordsKnown: boolean;
  onSpeaker?: (speaker: string | null) => void;
}) {
  if (!showFilter && !menuLabel) return null;
  const filters = FILTERS.filter(({ id }) => filterIds.includes(id));
  const choose = (pick: () => void) => {
    onViewOpenChange(false);
    pick();
    viewTriggerRef.current?.focus();
  };
  return (
    <div className="rv-filter">
      {showFilter ? (
        <SegmentedControl label="Filter" className="rv-kind-filter">
          {filters.map(({ id, label, icon }) => (
            <ToggleButton
              key={id}
              quiet
              pressed={effectiveFilter === id}
              aria-label={`${label}, ${counts[id] ?? "count unavailable"}`}
              tip={label}
              onClick={() => onFilter(id)}
            >
              {icon}
              <span className={icon ? "sr-only" : undefined}>{label}</span>{" "}
              <span className="sys-mono">{counts[id] ?? "—"}</span>
            </ToggleButton>
          ))}
        </SegmentedControl>
      ) : null}
      {menuLabel ? (
        <Menu
          open={viewOpen}
          onOpenChange={onViewOpenChange}
          label={menuLabel}
          className="ui-menu-root sys-menu"
          trigger={({ ref, ...props }) => (
            <button
              type="button"
              {...props}
              ref={(node) => {
                ref(node);
                viewTriggerRef.current = node;
              }}
              className="sys-icon-btn"
              data-active={speaker !== null || byTime ? "true" : undefined}
              aria-label={menuLabel}
              {...tip(menuLabel)}
            >
              <SystemIcon name="ellipsis" size={16} />
            </button>
          )}
        >
          {sortable ? (
            <MenuSection label="Sort">
              <MenuItem
                checked={!byTime}
                onSelect={() => choose(() => onSort?.("kind"))}
              >
                By kind
              </MenuItem>
              <MenuItem
                checked={byTime}
                onSelect={() => choose(() => onSort?.("time"))}
              >
                By time
              </MenuItem>
            </MenuSection>
          ) : null}
          {speakerMenu ? (
            <MenuSection label="Speaker">
              <MenuItem
                checked={speaker === null}
                onSelect={() => choose(() => onSpeaker?.(null))}
              >
                Everyone
              </MenuItem>
              {people.map((chip) => {
                const count = wordsKnown ? chip.open : null;
                return (
                  <MenuItem
                    key={chip.id}
                    checked={speaker === chip.id}
                    detail={count === null ? "—" : String(count)}
                    onSelect={() => choose(() => onSpeaker?.(chip.id))}
                  >
                    <span aria-hidden="true">{chip.label}</span>
                    <span className="sr-only">
                      {`${chip.label}, ${count ?? "count unavailable"}`}
                    </span>
                  </MenuItem>
                );
              })}
            </MenuSection>
          ) : null}
        </Menu>
      ) : null}
    </div>
  );
}
