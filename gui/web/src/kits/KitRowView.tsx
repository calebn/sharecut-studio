import { useRef, useState } from "react";
import { isDamagedKit, type KitListRow, type KitRow } from "../api";
import { SystemIcon } from "../system/SystemIcon";
import { Menu, MenuItem, Pill } from "../ui";
import { entryCount, kitVersionTag } from "./kitFormat";

export const DAMAGED_CHIP = "Can't be read";
export const UNUSABLE_CHIP = "Can't be added to an episode yet";
export const DAMAGED_NAME = "Unreadable kit";
export const MISSING_NOTE =
  "It can't be exported until its segments are back in the library.";
export const UNREADABLE_NOTE = "It can't be exported until that is fixed.";

type Props = {
  row: KitListRow;
  /** Marks the row a save just added or changed. */
  highlighted?: boolean;
  /** Why Export as file cannot run right now. */
  exportDisabledReason?: string;
  onExport: (row: KitRow) => void;
  onEdit?: (row: KitRow) => void;
  editDisabledReason?: string;
};

function RowMenu({
  row,
  exportDisabledReason,
  onExport,
  onEdit,
  editDisabledReason,
}: {
  row: KitRow;
  exportDisabledReason?: string;
  onExport: Props["onExport"];
  onEdit?: Props["onEdit"];
  editDisabledReason?: string;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label={`Actions for ${row.name}`}
      className="ui-menu-root sys-menu"
      trigger={(props) => (
        <button
          type="button"
          className="kit-more"
          aria-label={`More actions for ${row.name}`}
          data-kit-more={row.id}
          {...props}
          ref={(node) => {
            triggerRef.current = node;
            return props.ref(node);
          }}
        >
          <SystemIcon name="ellipsis" size={16} />
        </button>
      )}
    >
      {onEdit ? (
        <MenuItem
          disabledReason={editDisabledReason}
          onSelect={() => {
            triggerRef.current?.focus();
            setOpen(false);
            onEdit(row);
          }}
        >
          Edit kit
        </MenuItem>
      ) : null}
      {row.usable ? (
        <MenuItem
          disabledReason={exportDisabledReason}
          onSelect={() => {
            setOpen(false);
            onExport(row);
          }}
        >
          <SystemIcon name="download" size={16} />
          Export as file
        </MenuItem>
      ) : null}
    </Menu>
  );
}

export function KitRowView({
  row,
  highlighted = false,
  exportDisabledReason,
  onExport,
  onEdit,
  editDisabledReason,
}: Props) {
  if (isDamagedKit(row)) {
    return (
      <li className="kit-row" data-kit-row={row.id} data-damaged>
        <div className="kit-main">
          <span className="kit-name">{DAMAGED_NAME}</span>
          <span className="kit-tag kit-name--id">{row.id}</span>
          <Pill tone="warning">{DAMAGED_CHIP}</Pill>
          <span className="kit-problem">{row.problem}</span>
        </div>
        <span className="kit-warn">
          <SystemIcon name="triangle-alert" size={16} />
        </span>
      </li>
    );
  }
  // Export is offered exactly when the server says the kit is usable; it refuses the
  // rest (409 kit_segment_missing), whether a segment is absent or only unreadable.
  const exportable = row.usable;
  const editable = onEdit !== undefined;
  const detailsAvailable =
    row.edit_entries?.length === row.entries && Boolean(row.content_sha256);
  return (
    <li
      className="kit-row"
      data-kit-row={row.id}
      data-unusable={!row.usable || undefined}
      data-new={highlighted || undefined}
      tabIndex={-1}
    >
      <div className="kit-main">
        <span className="kit-name">{row.name}</span>
        <span className="kit-tag">{kitVersionTag(row)}</span>
        <span className="kit-meta">
          <span className="kit-count">{entryCount(row)}</span>
          {row.usable ? null : <Pill tone="warning">{UNUSABLE_CHIP}</Pill>}
        </span>
        {row.usable || !row.problem ? null : (
          <span className="kit-problem">{row.problem}</span>
        )}
        {exportable ? null : (
          <span className="kit-problem">
            {row.missing > 0 ? MISSING_NOTE : UNREADABLE_NOTE}
          </span>
        )}
      </div>
      {exportable || editable ? (
        <RowMenu
          row={row}
          exportDisabledReason={exportDisabledReason}
          onExport={onExport}
          onEdit={onEdit}
          editDisabledReason={
            editDisabledReason ??
            (detailsAvailable ? undefined : "Reload the kits to edit this one.")
          }
        />
      ) : null}
    </li>
  );
}
