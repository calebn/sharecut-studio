import {
  type FormEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useReducer,
  useRef,
  useState,
} from "react";
import type {
  KitListRow,
  KitRow,
  KitSaveResult,
  SegmentListRow,
  SegmentRow,
} from "../api";
import { useViewportClass } from "../hooks/useViewportClass";
import { Sheet } from "../system/Sheet";
import { Button, Field, InlineError } from "../ui";
import { type DisabledReason, selfWait } from "../ui/disabledReason";
import { isOff } from "../ui/focusTarget";
import { KitEntryRow } from "./KitEntryRow";
import { KitSegmentPicker } from "./KitSegmentPicker";
import {
  draftFromEntries,
  draftReducer,
  MAX_ENTRIES,
  startsAfterStart,
  usesOf,
} from "./kitDraft";
import { GONE_NAME, healthySegments, versionProblem } from "./kitEditorCopy";
import { kitNameProblem, matchKitName, nameHint, pyStrip } from "./kitName";
import { type KitSender, useKitSave } from "./useKitSave";

export const NEW_KIT_LABEL = "New kit";
export const EDIT_KIT_LABEL = "Edit kit";
export const SAVE_KIT_LABEL = "Save kit";
export const ENTRIES_LABEL = "Kit segments";
export const ENTRIES_EMPTY =
  "Add the segments this kit puts on a new episode, in order.";
export const NO_ENTRIES_REASON = "Add at least one segment.";
export const GONE_REASON =
  "Remove the segments that are no longer in the library.";
const VERSION_GONE_REASON = "Choose an available version for each segment.";
const CHECK_VERSIONS_REASON =
  "Load the segment library to check these versions.";
export const SAVING_TEXT = "Saving the kit…";
export const KIT_HELP =
  "A kit puts these segments on an episode that has none. Each follows the latest version unless you choose a specific version.";

type Props = {
  open: boolean;
  editing?: KitRow;
  kitsReloading?: boolean;
  onKitsChanged?: () => void;
  onClose: () => void;
  /** The segment library; null while it loads. */
  segments: readonly SegmentListRow[] | null;
  /** Why the segment library could not be read, when it could not. */
  segmentsError?: string | null;
  /** The kit library, to say whether the name makes a new kit or the next version. */
  kits: readonly KitListRow[] | null;
  /** Called with the reply after the kit is saved; the sheet closes itself. */
  onSaved: (result: KitSaveResult, name: string, count: number) => void;
  /** Read the segment library again: the studio said a segment is gone, or Try again. */
  onSegmentsChanged?: () => void;
  /** Replaces the request to the studio; stories use it to stand in a reply. */
  send?: KitSender;
};

type Focus =
  | { kind: "move"; uid: number; direction: "up" | "down" }
  | { kind: "remove"; index: number };

function nth(position: number, total: number): string {
  return `position ${position} of ${total}`;
}

export function KitEditorSheet({
  open,
  editing,
  kitsReloading = false,
  onKitsChanged,
  onClose,
  segments,
  segmentsError = null,
  kits,
  onSaved,
  onSegmentsChanged,
  send,
}: Props) {
  const phone = useViewportClass() === "phone";
  const formId = useId();
  const nameField = useRef<HTMLInputElement>(null);
  const saveButton = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const focus = useRef<Focus | null>(null);
  const [draft, dispatch] = useReducer(
    draftReducer,
    editing?.edit_entries ?? [],
    draftFromEntries,
  );
  const [name, setName] = useState(editing?.name ?? "");
  const [touched, setTouched] = useState(false);
  const [attemptedEmptySave, setAttemptedEmptySave] = useState(false);
  const [wasOpen, setWasOpen] = useState(open);
  // Spoken here, not as a toast: a toast would sit over Save in the bottom sheet.
  const [spoken, setSpoken] = useState("");

  const { saving, failure, refusal, save, clearFailure } = useKitSave(send);

  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      dispatch({ type: "reset", entries: editing?.edit_entries });
      setName(editing?.name ?? "");
      setTouched(false);
      setAttemptedEmptySave(false);
      setSpoken("");
      clearFailure();
    }
  }

  const healthy = healthySegments(segments);
  const byId = new Map(healthy.map((row) => [row.id, row]));
  const { entries } = draft;
  const lateStarts = startsAfterStart(entries);
  const entryName = (uid: number): string => {
    const found = entries.find((entry) => entry.uid === uid);
    return found ? (byId.get(found.segmentId)?.name ?? GONE_NAME) : "";
  };
  const gone =
    segments !== null && entries.some((entry) => !byId.has(entry.segmentId));
  const unavailableVersion = entries.some((entry) => {
    const segment = byId.get(entry.segmentId);
    return (
      segment !== undefined && versionProblem(entry.version, segment) !== null
    );
  });
  const currentKit = editing && kits?.find((row) => row.id === editing.id);
  const editChanged =
    editing !== undefined &&
    (!currentKit ||
      currentKit.version !== editing.version ||
      !("edit_entries" in currentKit) ||
      pyStrip(currentKit.name) !== pyStrip(editing.name) ||
      currentKit.content_sha256 !== editing.content_sha256);
  const editBlock = editing
    ? kitsReloading
      ? "Checking the latest kit version."
      : refusal === "kit_changed"
        ? "This kit changed. Cancel and reopen the latest version."
        : kits === null
          ? "Couldn't check the latest kit version. Cancel and reopen the kit."
          : editChanged
            ? "This kit changed. Cancel and reopen the latest version."
            : segments === null
              ? "Load the segment library to edit this kit."
              : undefined
    : undefined;
  const clearEditableFailure = () => {
    if (refusal !== "kit_changed") clearFailure();
  };
  const problem = kitNameProblem(name);
  const nameError = touched ? problem : null;
  const match = matchKitName(name, kits);
  const full = entries.length >= MAX_ENTRIES;

  let saveReason: DisabledReason | undefined;
  if (saving) saveReason = selfWait(SAVING_TEXT);
  else if (editBlock !== undefined) saveReason = editBlock;
  else if (entries.length === 0) saveReason = NO_ENTRIES_REASON;
  else if (gone) saveReason = GONE_REASON;
  else if (
    segments === null &&
    entries.some((entry) => entry.version !== undefined)
  )
    saveReason = CHECK_VERSIONS_REASON;
  else if (unavailableVersion) saveReason = VERSION_GONE_REASON;

  const emptySaveBlocked = problem === null && saveReason === NO_ENTRIES_REASON;
  const nameFieldHint =
    emptySaveBlocked && attemptedEmptySave
      ? NO_ENTRIES_REASON
      : editing
        ? `Editing v${editing.version}. Save creates a new version if anything changed.`
        : nameHint(match);
  const savingId = `${formId}-saving`;

  // After a move or a remove the control that had focus may be disabled or gone.
  useLayoutEffect(() => {
    const want = focus.current;
    if (!want) return;
    focus.current = null;
    if (want.kind === "move") {
      const row = list.current?.querySelector<HTMLElement>(
        `[data-kit-entry="${want.uid}"]`,
      );
      const same = row?.querySelector<HTMLButtonElement>(
        `[data-move="${want.direction}"]`,
      );
      const other = row?.querySelector<HTMLButtonElement>(
        `[data-move="${want.direction === "up" ? "down" : "up"}"]`,
      );
      (same && !isOff(same) ? same : other)?.focus();
      return;
    }
    const rows =
      list.current?.querySelectorAll<HTMLElement>("[data-kit-entry]");
    const target = rows?.[Math.min(want.index, rows.length - 1)];
    (
      target?.querySelector<HTMLElement>("[data-remove]") ?? nameField.current
    )?.focus();
  }, [draft]);

  // A refused save leaves the sheet open: put focus where the next step is.
  const wasSaving = useRef(false);
  useEffect(() => {
    if (wasSaving.current && !saving && failure !== null) {
      if (refusal === "kit_name_invalid") nameField.current?.focus();
      else saveButton.current?.focus();
      if (refusal === "kit_segment_missing") onSegmentsChanged?.();
      if (refusal === "kit_changed") onKitsChanged?.();
    }
    wasSaving.current = saving;
  }, [saving, failure, refusal, onSegmentsChanged, onKitsChanged]);

  const add = (segment: SegmentRow) => {
    if (full) return;
    dispatch({ type: "add", segmentId: segment.id, kind: segment.kind });
    setAttemptedEmptySave(false);
    clearEditableFailure();
    setSpoken(`Added ${segment.name} at position ${entries.length + 1}.`);
  };

  const move = (uid: number, by: -1 | 1) => {
    const from = entries.findIndex((entry) => entry.uid === uid);
    const to = from + by;
    if (from < 0 || to < 0 || to >= entries.length) return;
    dispatch({ type: "move", uid, by });
    clearEditableFailure();
    focus.current = { kind: "move", uid, direction: by < 0 ? "up" : "down" };
    setSpoken(`Moved ${entryName(uid)} to ${nth(to + 1, entries.length)}.`);
  };

  const remove = (uid: number) => {
    const index = entries.findIndex((entry) => entry.uid === uid);
    const removed = entryName(uid);
    dispatch({ type: "remove", uid });
    clearEditableFailure();
    focus.current = { kind: "remove", index };
    setSpoken(`Removed ${removed} from the kit.`);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (saving) return;
    if (problem !== null) {
      setTouched(true);
      nameField.current?.focus();
      return;
    }
    if (saveReason === NO_ENTRIES_REASON) {
      setAttemptedEmptySave(true);
      return;
    }
    if (saveReason !== undefined) return;
    const trimmed = pyStrip(name);
    const result = await save({
      name: trimmed,
      ...(editing
        ? {
            expected_version: editing.version,
            expected_content_sha256: editing.content_sha256,
          }
        : {}),
      entries: entries.map((entry) => ({
        segment_id: entry.segmentId,
        at: entry.at,
        ...(entry.version !== undefined ? { version: entry.version } : {}),
        ...(entry.note !== undefined ? { note: entry.note } : {}),
      })),
    });
    if (result === null) return;
    onSaved(result, trimmed, entries.length);
    onClose();
  };

  const close = () => {
    if (!saving) onClose();
  };

  return (
    <Sheet
      form={phone ? "bottom" : "end"}
      open={open}
      onClose={close}
      title={editing ? EDIT_KIT_LABEL : NEW_KIT_LABEL}
      detent="full"
      initialFocusRef={phone ? undefined : nameField}
      footer={
        <div className="kit-editor-actions">
          <Button
            onClick={close}
            disabledReason={saving ? SAVING_TEXT : undefined}
          >
            Cancel
          </Button>
          <Button
            ref={saveButton}
            type={emptySaveBlocked ? "button" : "submit"}
            form={formId}
            variant="primary"
            disabledReason={saveReason}
          >
            {SAVE_KIT_LABEL}
          </Button>
        </div>
      }
    >
      <form
        id={formId}
        className="kit-editor"
        noValidate
        onSubmit={(event) => void submit(event)}
      >
        <Field
          label="Name"
          hint={problem === null ? nameFieldHint : undefined}
          hintLive
          error={nameError}
        >
          {(control) => (
            <input
              {...control}
              ref={nameField}
              type="text"
              autoComplete="off"
              spellCheck
              readOnly={saving || editing !== undefined}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
                clearEditableFailure();
              }}
              onBlur={() => {
                if (name !== "") setTouched(true);
              }}
            />
          )}
        </Field>
        <p className="kit-problem">{KIT_HELP}</p>
        <section className="kit-editor-section">
          <h3 className="kit-editor-heading">In this kit</h3>
          {entries.length === 0 ? (
            <p className="kit-library-empty">{ENTRIES_EMPTY}</p>
          ) : (
            <ol ref={list} className="kit-entries" aria-label={ENTRIES_LABEL}>
              {entries.map((entry, index) => {
                const earlier = lateStarts.get(entry.uid);
                return (
                  <KitEntryRow
                    key={entry.uid}
                    entry={entry}
                    position={index + 1}
                    total={entries.length}
                    segment={byId.get(entry.segmentId) ?? null}
                    aheadOf={earlier === undefined ? null : entryName(earlier)}
                    disabled={saving}
                    busyId={savingId}
                    onAt={(at) => {
                      dispatch({ type: "setAt", uid: entry.uid, at });
                      clearEditableFailure();
                    }}
                    onVersion={(version) => {
                      dispatch({ type: "setVersion", uid: entry.uid, version });
                      clearEditableFailure();
                    }}
                    onMove={(by) => move(entry.uid, by)}
                    onRemove={() => remove(entry.uid)}
                  />
                );
              })}
            </ol>
          )}
        </section>
        <section className="kit-editor-section">
          <h3 className="kit-editor-heading">Add a segment</h3>
          <KitSegmentPicker
            rows={segments}
            error={segmentsError}
            onReload={onSegmentsChanged}
            busyId={savingId}
            used={(id) => usesOf(entries, id)}
            full={full}
            disabled={saving}
            onAdd={add}
          />
        </section>
        <p className="sr-only" role="status">
          {spoken}
        </p>
        {saving ? (
          <p id={savingId} className="kit-problem" role="status">
            {SAVING_TEXT}
          </p>
        ) : null}
        {editing && kitsReloading ? (
          <p className="kit-problem" role="status">
            {editBlock}
          </p>
        ) : null}
        <InlineError
          message={failure ?? (kitsReloading ? null : (editBlock ?? null))}
        />
      </form>
    </Sheet>
  );
}
