import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { HANDLE_DRAG_MIN_PX } from "../hooks/gestureConstants";
import { CloseButton, Dialog } from "../ui";
import { rootFontPx } from "../ui/rootFont";
import { useResizeObserver } from "../ui/useResizeObserver";
import { useStableCallback } from "../utils/useStableCallback";
import type { SystemIconName } from "./icons";
import { isImeKey } from "./imeKey";
import {
  DOCK_PX,
  dragHeight,
  INSPECTOR_DETENTS,
  type InspectorBounds,
  type InspectorDetent,
  type InspectorRect,
  placeCardAtRoot,
  riseVelocity,
  type Sample,
  settleDetent,
  steppedDetent,
  toggledDetent,
  VELOCITY_WINDOW_MS,
} from "./inspectorSheetMath";
import { PersonAvatar, type PersonData } from "./Person";
import { SystemIcon } from "./SystemIcon";
import { useGrab } from "./useGrab";
import { VerbButton } from "./VerbButton";

type InspectorRow = {
  id: string;
  /** A row without a label gives the control the whole width. */
  label?: string;
  control: ReactNode;
};

export type InspectorSection = {
  id: string;
  /** A titled section collapses by its heading; one without a title is always open. */
  title?: string;
  rows: readonly InspectorRow[];
  defaultCollapsed?: boolean;
};

type InspectorBase = {
  icon: SystemIconName;
  mark?: PersonData;
  name: string;
  /** The dialog's accessible name when the host keeps a fixed one; the name is then the visible title. */
  label?: string;
  /** Makes the name an inline field; the new name is reported on Enter or blur. */
  onRename?: (name: string) => void;
  sections: readonly InspectorSection[];
  onClose: () => void;
};

export type InspectorCardProps = InspectorBase & {
  form: "card";
  /** In the coordinates of `bounds`, the box the card is placed in. */
  anchor: InspectorRect;
  bounds: InspectorBounds;
  /** Chrome to keep uncovered, in the same coordinates as the anchor. */
  keepClear?: readonly InspectorRect[];
};

export type InspectorPhoneProps = InspectorBase & {
  form: "phone";
  /** The first detent. */
  dock?: ReactNode | ((atRest: boolean) => ReactNode);
  detent: InspectorDetent;
  onDetentChange: (detent: InspectorDetent) => void;
  /** Dragged down past the dock: the host clears the selection. */
  onDismiss: () => void;
};

export type InspectorHistory = {
  canUndo: boolean;
  canRedo: boolean;
  undoReason?: string;
  redoReason?: string;
  onUndo: () => void;
  onRedo: () => void;
};

/**
 * The Inspector taking the whole screen, as a modal dialog with Done: for a
 * frame too short to hold a card or a sheet with a field in it (large text on a
 * phone held sideways).
 */
export type InspectorTakeoverProps = InspectorBase & {
  form: "takeover";
  /** Undo and Redo in the header, since the app header is covered. Absent where history is not the person's to run. */
  history?: InspectorHistory;
};

type InspectorSheetProps =
  | InspectorCardProps
  | InspectorPhoneProps
  | InspectorTakeoverProps;

const DETENT_TEXT: Record<InspectorDetent, string> = {
  dock: "Dock",
  half: "Half height",
  full: "Full height",
};

const TOUCH_TAP_SLOP_PX = 8;

const LINE_BREAK = /[\r\n\u0085\u2028\u2029]/;
const LINE_BREAKS = /\s*[\r\n\u0085\u2028\u2029]\s*/g;

const foldLineBreaks = (text: string) => text.replace(LINE_BREAKS, " ");

const sizesItself = () =>
  typeof CSS !== "undefined" &&
  typeof CSS.supports === "function" &&
  CSS.supports("field-sizing", "content");

function Name({ name, onRename }: Pick<InspectorBase, "name" | "onRename">) {
  if (!onRename) return <>{name}</>;
  return <NameField name={name} onRename={onRename} />;
}

function NameField({
  name,
  onRename,
}: {
  name: string;
  onRename: (name: string) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const finish = useStableCallback((commit: boolean) => {
    const next = draft?.trim();
    setDraft(null);
    if (commit && next && next !== name) onRename(next);
  });
  const fit = useStableCallback(() => {
    const el = field.current;
    if (!el || sizesItself()) return;
    el.style.blockSize = "auto";
    if (el.scrollHeight > 0) {
      el.style.blockSize = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`;
    }
  });
  const value = draft ?? name;
  useLayoutEffect(() => {
    fit();
  }, [fit, value]);
  useResizeObserver(field, fit, !sizesItself());
  useEffect(() => {
    const el = field.current;
    if (!el) return;
    const onBeforeInput = (event: InputEvent) => {
      if (event.isComposing) return;
      if (
        event.inputType === "insertLineBreak" ||
        event.inputType === "insertParagraph"
      ) {
        event.preventDefault();
        finish(true);
        return;
      }
      if (
        event.inputType !== "insertFromPaste" &&
        event.inputType !== "insertFromDrop"
      ) {
        return;
      }
      const text = event.data ?? event.dataTransfer?.getData("text/plain");
      if (!text || !LINE_BREAK.test(text)) return;
      event.preventDefault();
      el.setRangeText(
        foldLineBreaks(text),
        el.selectionStart,
        el.selectionEnd,
        "end",
      );
      setDraft(el.value);
    };
    el.addEventListener("beforeinput", onBeforeInput);
    return () => el.removeEventListener("beforeinput", onBeforeInput);
  }, [finish]);
  return (
    <textarea
      ref={field}
      className="sys-inspector-name"
      aria-label="Name"
      rows={1}
      enterKeyHint="done"
      autoComplete="off"
      spellCheck={false}
      value={value}
      onChange={(event) => setDraft(foldLineBreaks(event.target.value))}
      onBlur={() => finish(true)}
      onKeyDown={(event) => {
        if (isImeKey(event)) return;
        if (event.key === "Enter") {
          event.preventDefault();
          finish(true);
        } else if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          finish(false);
        }
      }}
    />
  );
}

function Header({
  icon,
  mark,
  name,
  onRename,
  onClose,
}: Pick<InspectorBase, "icon" | "mark" | "name" | "onRename"> &
  Partial<Pick<InspectorBase, "onClose">>) {
  return (
    <div className="sys-sheet-header sys-inspector-header">
      {mark ? (
        <PersonAvatar person={mark} size={24} />
      ) : (
        <SystemIcon name={icon} size={16} />
      )}
      <h2 className="sys-sheet-title">
        <Name name={name} onRename={onRename} />
      </h2>
      {onClose ? <CloseButton onClick={onClose} /> : null}
    </div>
  );
}

function Rows({ rows }: { rows: readonly InspectorRow[] }) {
  return rows.map((row) => (
    <div
      key={row.id}
      className="sys-inspector-row"
      data-row={row.id}
      data-unlabelled={row.label ? undefined : ""}
    >
      {row.label ? (
        <span className="sys-inspector-label">{row.label}</span>
      ) : null}
      <div className="sys-inspector-slot">{row.control}</div>
    </div>
  ));
}

function Section({ section }: { section: InspectorSection }) {
  const [collapsed, setCollapsed] = useState(
    Boolean(section.title && section.defaultCollapsed),
  );
  const bodyId = useId();
  if (!section.title) {
    return (
      <div className="sys-inspector-section">
        <div className="sys-inspector-rows">
          <Rows rows={section.rows} />
        </div>
      </div>
    );
  }
  return (
    <div
      className="sys-inspector-section"
      data-collapsed={collapsed || undefined}
    >
      <h3 className="sys-inspector-heading">
        <button
          type="button"
          className="sys-inspector-toggle"
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          onClick={() => setCollapsed((was) => !was)}
        >
          <SystemIcon name="chevron-down" size={14} />
          {section.title}
        </button>
      </h3>
      <div id={bodyId} className="sys-inspector-rows" hidden={collapsed}>
        <Rows rows={section.rows} />
      </div>
    </div>
  );
}

function Sections({ sections }: { sections: readonly InspectorSection[] }) {
  return (
    <div className="sys-inspector-scroll">
      {sections.map((section) => (
        <Section key={section.id} section={section} />
      ))}
    </div>
  );
}

/** Escape closes, unless a field inside took it for itself. */
function closeOnEscape(onClose: () => void) {
  return (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (isImeKey(event)) return;
    // The menu owns Escape and restores focus to its trigger.
    if (
      event.target instanceof Element &&
      event.target.closest('[role="menu"]')
    )
      return;
    event.stopPropagation();
    onClose();
  };
}

function Card({
  icon,
  mark,
  name,
  label,
  onRename,
  sections,
  onClose,
  anchor,
  bounds,
  keepClear,
}: InspectorCardProps) {
  const place = placeCardAtRoot(anchor, bounds, keepClear, rootFontPx());
  const style: CSSProperties = {
    insetInlineStart: place.inline,
    maxBlockSize: place.maxBlock,
    ...(place.side === "below"
      ? { insetBlockStart: place.block }
      : { insetBlockEnd: place.block }),
  };
  return (
    <section
      className="sys-sheet sys-inspector sys-inspector--card"
      role="dialog"
      aria-modal="false"
      aria-label={label ?? name}
      data-side={place.side}
      style={style}
    >
      <div
        role="presentation"
        className="sys-inspector-keys"
        onKeyDown={closeOnEscape(onClose)}
      >
        <div
          tabIndex={-1}
          className="sys-inspector-anchor"
          data-inspector-anchor
        />
        <Header
          icon={icon}
          mark={mark}
          name={name}
          onRename={onRename}
          onClose={onClose}
        />
        <Sections sections={sections} />
      </div>
    </section>
  );
}

const DOCK_REM = 4;
const DOCK_TOLERANCE_PX = 0.5;

type Drag = {
  start: number;
  container: number;
  dock: number;
  rootPx: number;
  height: number;
};

function Phone({
  icon,
  mark,
  name,
  label,
  onRename,
  sections,
  onClose,
  dock,
  detent,
  onDetentChange,
  onDismiss,
}: InspectorPhoneProps) {
  const sheet = useRef<HTMLElement>(null);
  const samples = useRef<Sample[]>([]);
  const drag = useRef<Drag | null>(null);
  const [dragging, setDragging] = useState<number | null>(null);
  const atRest = detent === "dock" && dragging === null;
  const [nameExtra, setNameExtra] = useState(0);
  const measureName = useStableCallback(() => {
    const field = sheet.current?.querySelector<HTMLElement>(
      ".sys-inspector-name",
    );
    const one = field
      ? Number.parseFloat(getComputedStyle(field).minHeight)
      : 0;
    setNameExtra(
      field ? Math.max(0, Math.round(field.offsetHeight - (one || 0))) : 0,
    );
  });
  useResizeObserver(
    () => sheet.current?.querySelector(".sys-inspector-name"),
    measureName,
  );
  // A sheet that drops to the dock reopens at the top of its fields.
  useEffect(() => {
    if (detent !== "dock") return;
    const content = sheet.current?.querySelector(".sys-inspector-scroll");
    if (content) content.scrollTop = 0;
  }, [detent]);
  const grab = useGrab<"grip">({
    axis: "y",
    slop: (_grip, event) =>
      event.pointerType === "mouse" ? HANDLE_DRAG_MIN_PX : TOUCH_TAP_SLOP_PX,
    canGrab: () => true,
    onStart: () => {
      const el = sheet.current;
      const container = (el?.offsetParent ?? el?.parentElement)?.clientHeight;
      if (!el || !container) return false;
      const start = el.getBoundingClientRect().height;
      const rootPx = rootFontPx();
      const dock =
        el
          .querySelector<HTMLElement>(".sys-inspector-dock")
          ?.getBoundingClientRect().height ||
        rootPx * DOCK_REM ||
        DOCK_PX;
      drag.current = { start, container, dock, rootPx, height: start };
      samples.current = [];
      setDragging(start);
      return true;
    },
    onMove: (_grip, move, t) => {
      const gesture = drag.current;
      if (!gesture) return;
      gesture.height = dragHeight(gesture.start, move.dy, gesture.container);
      samples.current = [
        ...samples.current.filter(
          (sample) => t - sample.t <= VELOCITY_WINDOW_MS,
        ),
        { t, height: gesture.height },
      ];
      setDragging(gesture.height);
    },
    onEnd: (_grip, committed, at) => {
      const gesture = drag.current;
      drag.current = null;
      setDragging(null);
      if (!gesture || !committed) return;
      const next = settleDetent(
        gesture.height,
        riseVelocity(samples.current, at),
        gesture.container,
        gesture.start <= gesture.dock + DOCK_TOLERANCE_PX,
        gesture.dock,
        gesture.rootPx,
      );
      if (next === "dismiss") onDismiss();
      else if (next !== detent) onDetentChange(next);
    },
  });
  const onGripKey = (event: KeyboardEvent<HTMLElement>) => {
    const next =
      event.key === "ArrowUp" || event.key === "ArrowRight"
        ? steppedDetent(detent, 1)
        : event.key === "ArrowDown" || event.key === "ArrowLeft"
          ? steppedDetent(detent, -1)
          : event.key === "Home"
            ? "dock"
            : event.key === "End"
              ? "full"
              : event.key === "Enter" || event.key === " "
                ? toggledDetent(detent)
                : null;
    if (!next) return;
    event.preventDefault();
    event.stopPropagation();
    if (next !== detent) onDetentChange(next);
  };
  const style = {
    "--sys-inspector-name-extra": `${nameExtra}px`,
    ...(dragging === null ? {} : { "--sys-inspector-h": `${dragging}px` }),
  } as CSSProperties;
  return (
    <section
      ref={sheet}
      className="sys-inspector sys-inspector--phone"
      role="dialog"
      aria-modal="false"
      aria-label={label ?? name}
      data-detent={detent}
      data-dragging={dragging === null ? undefined : ""}
      style={style}
    >
      <div
        role="presentation"
        className="sys-inspector-keys"
        onKeyDown={closeOnEscape(onClose)}
      >
        <div
          tabIndex={-1}
          className="sys-inspector-anchor"
          data-inspector-anchor
        />
        <div
          className="sys-inspector-grip"
          role="slider"
          tabIndex={0}
          aria-label="Sheet height"
          aria-orientation="vertical"
          aria-valuemin={0}
          aria-valuemax={2}
          aria-valuenow={INSPECTOR_DETENTS.indexOf(detent)}
          aria-valuetext={DETENT_TEXT[detent]}
          {...grab.handlers("grip")}
          onClick={(event) => {
            if (grab.consumeClick(event)) return;
            onDetentChange(toggledDetent(detent));
          }}
          onKeyDown={onGripKey}
        >
          <span className="sys-inspector-grip-bar" aria-hidden="true" />
        </div>
        <div className="sys-sheet sys-inspector-surface">
          <div className="sys-inspector-dock">
            {typeof dock === "function" ? dock(atRest) : dock}
          </div>
          <div className="sys-inspector-content" inert={atRest}>
            <Header
              icon={icon}
              mark={mark}
              name={name}
              onRename={onRename}
              onClose={onClose}
            />
            <Sections sections={sections} />
          </div>
        </div>
      </div>
    </section>
  );
}

/**
 * The Inspector sheet (design system 9a). A card of header, collapsible sections
 * and rows of label and control on desktop and tablet, and a bottom sheet with
 * three detents on phone. It owns the frame and the gestures; the host owns the
 * values, which apply as they change.
 */
export function InspectorSheet(props: InspectorSheetProps) {
  if (props.form === "card") return <Card {...props} />;
  if (props.form === "takeover") return <Takeover {...props} />;
  return <Phone {...props} />;
}

/** A field that took Escape for itself must not also close the dialog. */
function keepEscapeFromField(event: KeyboardEvent<HTMLElement>) {
  if (event.key === "Escape" && event.defaultPrevented) event.stopPropagation();
}

function Takeover({
  icon,
  mark,
  name,
  label,
  onRename,
  sections,
  history,
  onClose,
}: InspectorTakeoverProps) {
  const done = useRef<HTMLButtonElement>(null);
  return (
    <Dialog
      open
      fullScreen
      onClose={onClose}
      title={label ?? name}
      panelClassName="sys-inspector-takeover"
      shortcuts={["history.undo", "history.redo"]}
      initialFocusRef={done}
      headerStart={
        <div className="sys-inspector-header sys-inspector-header--takeover">
          {mark ? (
            <PersonAvatar person={mark} size={24} />
          ) : (
            <SystemIcon name={icon} size={16} />
          )}
          <span className="sys-sheet-title">
            <Name name={name} onRename={onRename} />
          </span>
        </div>
      }
      headerEnd={
        <>
          {history ? (
            <>
              <VerbButton
                verb="undo"
                disabled={!history.canUndo}
                {...(history.canUndo ? {} : { title: history.undoReason })}
                onClick={history.onUndo}
              />
              <VerbButton
                verb="redo"
                disabled={!history.canRedo}
                {...(history.canRedo ? {} : { title: history.redoReason })}
                onClick={history.onRedo}
              />
            </>
          ) : null}
          <button
            ref={done}
            type="button"
            className="ui-control modifier-action primary"
            onClick={onClose}
          >
            Done
          </button>
        </>
      }
    >
      <div
        role="presentation"
        className="sys-inspector sys-inspector--takeover"
        onKeyDown={keepEscapeFromField}
      >
        <Sections sections={sections} />
      </div>
    </Dialog>
  );
}
