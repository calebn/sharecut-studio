import { useLayoutEffect, useRef, useState } from "react";
import type { SavedSnapshotView } from "../../types/project";
import { Icon, Menu, MenuItem } from "../../ui";
import { relativeTime } from "../../utils/relativeTime";
import { SaveSnapshotForm } from "./SaveSnapshotForm";

type SnapshotActions = {
  onPreview: (snapshot: SavedSnapshotView) => void;
  onGoBack: (snapshot: SavedSnapshotView) => void;
  onRename: (snapshot: SavedSnapshotView, name: string) => Promise<boolean>;
  onDelete: (snapshot: SavedSnapshotView) => void;
};

function SnapshotRow({
  snapshot,
  selected,
  taken,
  actions,
}: {
  snapshot: SavedSnapshotView;
  selected: boolean;
  taken: readonly string[];
  actions: SnapshotActions;
}) {
  const [open, setOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const refocus = useRef(false);
  const rowRef = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (renaming || !refocus.current) return;
    refocus.current = false;
    rowRef.current
      ?.querySelector<HTMLButtonElement>(".history-snapshot-more")
      ?.focus();
  }, [renaming]);
  const age = relativeTime(snapshot.created_at, new Date());
  const stopRenaming = () => {
    refocus.current = true;
    setRenaming(false);
  };
  if (renaming) {
    return (
      <SaveSnapshotForm
        initialName={snapshot.name}
        taken={taken}
        except={snapshot.name}
        label="Snapshot name"
        submitLabel="Rename"
        onSubmit={async (name) => {
          if (
            name === snapshot.name ||
            (await actions.onRename(snapshot, name))
          )
            stopRenaming();
        }}
        onCancel={stopRenaming}
      />
    );
  }
  return (
    <div className="history-snapshot" ref={rowRef}>
      <button
        type="button"
        className={`history-row clickable${selected ? " selected" : ""}`}
        data-snapshot-id={snapshot.id}
        aria-pressed={selected}
        onClick={() => actions.onPreview(snapshot)}
      >
        <span className="history-kind" aria-hidden="true">
          <Icon name="bookmark" size={14} />
        </span>
        <span className="history-title">
          <span className="history-label">{snapshot.name}</span>
        </span>
        {age ? <span className="history-when">{age}</span> : null}
      </button>
      <Menu
        open={open}
        onOpenChange={setOpen}
        label={`Actions for ${snapshot.name}`}
        className="ui-menu-root sys-menu"
        trigger={(props) => (
          <button
            type="button"
            className="history-snapshot-more"
            aria-label={`More actions for ${snapshot.name}`}
            {...props}
          >
            <Icon name="more" size={16} />
          </button>
        )}
      >
        <MenuItem
          onSelect={() => {
            setOpen(false);
            actions.onGoBack(snapshot);
          }}
        >
          Go back to this…
        </MenuItem>
        <MenuItem
          onSelect={() => {
            setOpen(false);
            setRenaming(true);
          }}
        >
          Rename
        </MenuItem>
        <MenuItem
          onSelect={() => {
            setOpen(false);
            actions.onDelete(snapshot);
          }}
        >
          Delete
        </MenuItem>
      </Menu>
    </div>
  );
}

export function SnapshotList({
  snapshots,
  selectedId,
  actions,
}: {
  snapshots: readonly SavedSnapshotView[];
  selectedId: string | null;
  actions: SnapshotActions;
}) {
  if (snapshots.length === 0) return null;
  const taken = snapshots.map((s) => s.name);
  const newestFirst = [...snapshots].sort((a, b) =>
    b.created_at.localeCompare(a.created_at),
  );
  return (
    <section className="history-snapshots" aria-label="Snapshots">
      <h3 className="history-section-title">Snapshots</h3>
      <ul className="history-snapshot-list">
        {newestFirst.map((snapshot) => (
          <li key={snapshot.id}>
            <SnapshotRow
              snapshot={snapshot}
              selected={selectedId === snapshot.id}
              taken={taken}
              actions={actions}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
