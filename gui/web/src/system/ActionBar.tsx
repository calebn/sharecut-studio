import {
  type ButtonHTMLAttributes,
  type CSSProperties,
  createContext,
  type ReactNode,
  type RefObject,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Button, Menu, MenuItem, SegmentedControl, ToggleButton } from "../ui";
import type { AnchorRect, PanelPlacer } from "../ui/anchoredPlacement";
import {
  disabledAttrs,
  isUnavailable,
  useDisabledReasonNote,
} from "../ui/disabledReason";
import { type AnchorExclusion, useAnchoredPanel } from "../ui/useAnchoredPanel";
import { useResizeObserver } from "../ui/useResizeObserver";
import {
  type BarItem,
  type BarSplit,
  foldDock,
  isOptionsRow,
  slotsOf,
} from "./actionBarSlots";
import { dockLayout } from "./dockLayout";
import { type BarId, barDisplay } from "./editActionSets";
import type { SystemIconName } from "./icons";
import { Sheet } from "./Sheet";
import { SplitPopover } from "./SplitPopover";
import { SystemIcon } from "./SystemIcon";
import { type MoreOnMount, useActionMoreRequest } from "./useActionMoreRequest";
import { useBarFocusRescue } from "./useBarFocusRescue";
import { useFloatingFold } from "./useFloatingFold";

export type { BarItem };

export type ActionBarPlacement =
  | {
      readonly form: "floating";
      readonly anchorRef: RefObject<HTMLElement | null>;
      readonly exclusion?: AnchorExclusion;
      /** A value that moves the anchor without a scroll or resize. */
      readonly moves?: unknown;
      /** The side tried first; above, flipping below when the bar would cross `clearTop` or the screen edge. */
      readonly prefer?: "above" | "below";
      readonly clearTop?: () => number;
      /** The viewport x the bar must stay right of (the sticky track headers while it is pinned). */
      readonly clearStart?: () => number;
      /** The rect to place against; see `DialogAnchor.rect`. */
      readonly rect?: () => AnchorRect | null;
      readonly placer?: PanelPlacer | null;
      /** The anchor has scrolled out of its box and the bar rides at the edge. */
      readonly pinned?: boolean;
      readonly avail?: number | null;
    }
  | { readonly form: "dock" }
  | { readonly form: "inline" };

export type ActionBarProps = {
  readonly placement: ActionBarPlacement;
  /** The Scope chip, a count, or a link such as Review's Open in Edit. */
  readonly leading?: ReactNode;
  /** In the order given: the bar never sorts. A `more` item opens `more`. */
  readonly items: readonly BarItem[];
  readonly more?: readonly BarItem[];
  /** Trailing and accent filled. Only a real gate sets `disabledReason`. */
  readonly primary?: BarItem & { readonly disabledReason?: string };
  /** Review's A/B, in the middle of the dock. */
  readonly center?: ReactNode;
  /** After the verbs where a guest has no primary. */
  readonly trailing?: ReactNode;
  readonly leadingSlots?: number;
  /** Dock slots the trailing node needs beyond its own one (a labelled control beside Clear). */
  readonly trailingSlots?: number;
  readonly reserveEnd?: boolean;
  readonly ariaLabel?: string;
  readonly moreRequest?: number;
  readonly moreOnMount?: MoreOnMount;
  readonly onVerb: (id: BarId, arg?: string) => void;
};

type Look = "floating" | "dock" | "inline";

const AB_LETTER: Partial<Record<BarId, string>> = {
  hearBefore: "A",
  hearAfter: "B",
};

const labelOf = (item: BarItem) => item.label ?? barDisplay(item.id).label;
const titleOf = (item: BarItem) =>
  `${item.hint ?? labelOf(item)}${barDisplay(item.id).hint}`;

type LookButtonProps = Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "title"
> & {
  look: Look;
  item: BarItem;
};

function LookButton({ look, item, ...rest }: LookButtonProps) {
  const display = barDisplay(item.id);
  const label = labelOf(item);
  const letter = AB_LETTER[item.id];
  const glyph = item.icon ?? display.icon;
  const common = {
    type: "button",
    title: titleOf(item),
    "aria-keyshortcuts": display.shortcut,
    "aria-pressed": item.pressed,
    "aria-describedby": item.describedBy,
    ...disabledAttrs(item.disabledReason),
    ...rest,
  } as const;
  if (look === "inline") {
    return (
      <Button
        variant={item.tone === "link" ? "link" : "default"}
        {...common}
        aria-label={letter ? label : undefined}
      >
        {letter ?? (
          <>
            {glyph ? <SystemIcon name={glyph} size={16} /> : null}
            {label}
          </>
        )}
      </Button>
    );
  }
  if (look === "dock") {
    return (
      <button
        className="sys-actions-dock-btn"
        {...common}
        aria-label={letter ? label : undefined}
      >
        {letter ?? (
          <>
            {glyph ? <SystemIcon name={glyph} size={20} /> : null}
            <span className="sys-actions-dock-label">{label}</span>
          </>
        )}
      </button>
    );
  }
  return (
    <button
      className="sys-icon-btn sys-actions-icon"
      {...common}
      aria-label={label}
    >
      {letter ?? (glyph ? <SystemIcon name={glyph} size={16} /> : null)}
    </button>
  );
}

function PrimaryButton({
  look,
  item,
  onVerb,
}: {
  look: Look;
  item: NonNullable<ActionBarProps["primary"]>;
  onVerb: ActionBarProps["onVerb"];
}) {
  const glyph = item.icon ?? barDisplay(item.id).icon;
  const label = labelOf(item);
  const size = look === "dock" ? 20 : 16;
  const icon = glyph ? <SystemIcon name={glyph} size={size} /> : null;
  return (
    <Button
      variant="primary"
      className={
        look === "inline"
          ? undefined
          : `sys-actions-primary sys-actions-primary--${look}`
      }
      title={titleOf(item)}
      aria-keyshortcuts={barDisplay(item.id).shortcut}
      aria-label={look === "floating" ? label : undefined}
      onClick={() => onVerb(item.id)}
      aria-describedby={item.describedBy}
      {...disabledAttrs(item.disabledReason)}
    >
      {icon}
      {look === "floating" ? null : look === "dock" ? (
        <span className="sys-actions-dock-label">{label}</span>
      ) : (
        label
      )}
    </Button>
  );
}

function SegmentedItem({
  look,
  item,
  onVerb,
}: {
  look: Look;
  item: BarItem;
  onVerb: ActionBarProps["onVerb"];
}) {
  const size = look === "dock" ? 20 : 16;
  return (
    <SegmentedControl label={labelOf(item)}>
      {(item.options ?? []).map((option) => (
        <ToggleButton
          key={option.value}
          quiet
          pressed={option.pressed}
          title={option.label}
          aria-label={option.label}
          disabledReason={item.disabledReason}
          onClick={() => onVerb(item.id, option.value)}
        >
          <SystemIcon name={option.icon} size={size} />
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}

function SplitItem({
  look,
  item,
  split,
  onVerb,
}: {
  look: Look;
  item: BarItem;
  split: BarSplit;
  onVerb: ActionBarProps["onVerb"];
}) {
  const [open, setOpen] = useState(false);
  const chevronRef = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);
  const gated = isUnavailable(item.disabledReason);
  return (
    <span className="sys-actions-split">
      <LookButton look={look} item={item} onClick={() => onVerb(item.id)} />
      <button
        ref={chevronRef}
        type="button"
        className="sys-icon-btn sys-actions-split-chevron"
        aria-label={split.label}
        title={split.label}
        aria-haspopup="dialog"
        aria-expanded={open && !gated}
        aria-describedby={item.describedBy}
        {...disabledAttrs(item.disabledReason)}
        onClick={() => setOpen((was) => !was)}
      >
        <SystemIcon name="chevron-down" size={12} />
      </button>
      {open && !gated ? (
        <SplitPopover
          anchorRef={chevronRef}
          label={split.label}
          onClose={close}
        >
          {split.content}
        </SplitPopover>
      ) : null}
    </span>
  );
}

function MoreMenu({
  look,
  rows,
  onVerb,
  request,
  moreOnMount,
  describedBy,
}: {
  look: Look;
  rows: readonly BarItem[];
  onVerb: ActionBarProps["onVerb"];
  request?: number;
  moreOnMount?: MoreOnMount;
  describedBy?: string;
}) {
  const { open, setOpen, triggerProps } = useActionMoreRequest(
    request,
    moreOnMount,
  );
  const [sheetId, setSheetId] = useState<string | null>(null);
  const sheet =
    sheetId === null
      ? null
      : (rows.find((row) => isOptionsRow(row) && row.id === sheetId)?.split ??
        null);
  return (
    <>
      <Menu
        open={open}
        onOpenChange={setOpen}
        label="More actions"
        className="ui-menu-root sys-menu sys-more-menu"
        trigger={(trigger) => (
          <LookButton
            look={look}
            item={{ id: "more", describedBy }}
            {...triggerProps(trigger)}
          />
        )}
      >
        {rows.map((row) => {
          const glyph =
            row.icon ??
            (isOptionsRow(row)
              ? "sliders-horizontal"
              : barDisplay(row.id).icon);
          return (
            <MenuItem
              key={row.arg ? `${row.id}:${row.arg}` : row.id}
              disabledReason={row.disabledReason}
              title={row.hint ? titleOf(row) : undefined}
              onSelect={() => {
                setOpen(false);
                if (isOptionsRow(row)) setSheetId(row.id);
                onVerb(row.id, row.arg);
              }}
            >
              {glyph ? <SystemIcon name={glyph} size={16} /> : null}
              {labelOf(row)}
            </MenuItem>
          );
        })}
      </Menu>
      {sheet ? (
        <Sheet
          form="bottom"
          detent="fit"
          title={sheet.label}
          onClose={() => setSheetId(null)}
        >
          {sheet.content}
        </Sheet>
      ) : null}
    </>
  );
}

function Items({
  look,
  items,
  more,
  onVerb,
  moreRequest,
}: {
  look: Look;
  items: readonly BarItem[];
  more: readonly BarItem[];
  onVerb: ActionBarProps["onVerb"];
  moreRequest?: number;
}) {
  return slotsOf(items).map((slot) => {
    const [first, second] = slot as [BarItem, BarItem | undefined];
    if (second)
      return (
        <span
          key={first.id}
          role="group"
          aria-label="Hear before and after"
          className="sys-actions-ab"
        >
          {slot.map((item) => (
            <LookButton
              key={item.id}
              look={look}
              item={item}
              onClick={() => onVerb(item.id)}
            />
          ))}
        </span>
      );
    if (first.split && look !== "dock")
      return (
        <SplitItem
          key={first.id}
          look={look}
          item={first}
          split={first.split}
          onVerb={onVerb}
        />
      );
    if (first.options)
      return (
        <SegmentedItem
          key={first.id}
          look={look}
          item={first}
          onVerb={onVerb}
        />
      );
    return first.id === "more" ? (
      <MoreMenu
        key={first.id}
        look={look}
        rows={more}
        onVerb={onVerb}
        request={moreRequest}
        describedBy={first.describedBy}
      />
    ) : (
      <LookButton
        key={first.id}
        look={look}
        item={first}
        onClick={() => onVerb(first.id)}
      />
    );
  });
}

type FormProps = Omit<ActionBarProps, "placement" | "ariaLabel"> & {
  ariaLabel: string;
};

function Inline({
  leading,
  items,
  more = [],
  primary,
  center,
  trailing,
  ariaLabel,
  onVerb,
  moreRequest,
}: FormProps) {
  const root = useRef<HTMLDivElement>(null);
  useBarFocusRescue(root);
  return (
    <div
      ref={root}
      className="sys-actions sys-actions--inline"
      role="group"
      aria-label={ariaLabel}
    >
      {leading}
      {center}
      {items.length > 0 || primary ? (
        <span className="sys-actions-decide">
          <Items
            look="inline"
            items={items}
            more={more}
            onVerb={onVerb}
            moreRequest={moreRequest}
          />
          {primary ? (
            <PrimaryButton look="inline" item={primary} onVerb={onVerb} />
          ) : null}
        </span>
      ) : null}
      {trailing ? (
        <span className="sys-actions-trailing">{trailing}</span>
      ) : null}
    </div>
  );
}

const DOCK_SLACK = 2;
const DOCK_FLOOR_SLOTS = 2;

type DockMeasure = {
  width: number;
  chip: number;
  nameNatural: number;
  pitch: number;
  rem: number;
};
const UNMEASURED: DockMeasure = {
  width: 0,
  chip: 0,
  nameNatural: 0,
  pitch: 0,
  rem: 0,
};

const NAME_PADDING_REM = 0.5;

const DockNameContext = createContext(false);

function readDockMeasure(start: HTMLElement): DockMeasure {
  let chip = 0;
  for (const child of Array.from(start.children))
    if (child.classList.contains("sys-scope"))
      chip += (child as HTMLElement).offsetWidth;
  const rem = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  const unit = Number.isFinite(rem) ? rem : 16;
  const button = start
    .closest(".sys-actions--dock")
    ?.querySelector(".sys-actions-dock-btn");
  const minimum = button
    ? Number.parseFloat(getComputedStyle(button).minInlineSize)
    : Number.NaN;
  const name = start.querySelector(".sys-actions-object-name");
  let nameNatural = 0;
  if (name) {
    const range = document.createRange();
    range.selectNodeContents(name);
    const text = Math.ceil(range.getBoundingClientRect().width);
    if (text > 0) nameNatural = text + NAME_PADDING_REM * unit;
  }
  return {
    width: start.clientWidth,
    chip,
    nameNatural,
    pitch: Number.isFinite(minimum) && minimum > 0 ? minimum : 3 * unit,
    rem: unit,
  };
}

function Dock({
  leading,
  items,
  more = [],
  primary,
  center,
  trailing,
  leadingSlots = 0,
  trailingSlots = 0,
  reserveEnd = false,
  ariaLabel,
  onVerb,
  moreRequest,
  moreOnMount,
}: FormProps) {
  const grip = items.some((item) => item.id === "inspect");
  const root = useRef<HTMLDivElement>(null);
  useBarFocusRescue(root);
  const startRef = useRef<HTMLDivElement>(null);
  const [measure, setMeasure] = useState<DockMeasure>(UNMEASURED);
  const [extra, setExtra] = useState({ key: "", buttons: 0 });
  const key = `${items.map((item) => `${item.id}:${item.label}`).join()}|${measure.width}|${measure.chip}|${measure.nameNatural}|${measure.pitch}`;
  const lost = extra.key === key ? extra.buttons : 0;
  const slots = slotsOf(
    items.filter((item) => item.id !== "more" && item.id !== "inspect"),
  ).map((slot) => slot.length);
  const layout =
    measure.width > 0
      ? dockLayout({
          slot: measure.width,
          chip: measure.chip,
          pitch: measure.pitch,
          slack: DOCK_SLACK,
          rem: measure.rem,
          nameNatural: measure.nameNatural,
          slots,
          floorSlots: measure.chip > 0 ? slots.length : DOCK_FLOOR_SLOTS,
          moreAlways: more.length > 0 || items.some((item) => item.split),
          lost,
        })
      : undefined;
  const folded = foldDock(
    items,
    more,
    (primary !== undefined ? 1 : 0) +
      leadingSlots +
      (trailing || reserveEnd ? 1 + trailingSlots : 0),
    layout?.capacity,
  );
  const measureStart = useCallback(() => {
    const start = startRef.current;
    if (!start) return;
    const next = readDockMeasure(start);
    setMeasure((prev) =>
      prev.width === next.width &&
      prev.chip === next.chip &&
      prev.nameNatural === next.nameNatural &&
      prev.pitch === next.pitch &&
      prev.rem === next.rem
        ? prev
        : next,
    );
  }, []);
  useResizeObserver(startRef, measureStart);
  useEffect(() => {
    void document.fonts?.ready.then(measureStart);
  }, [measureStart]);
  useLayoutEffect(measureStart);
  useLayoutEffect(() => {
    const start = startRef.current;
    if (!start) return;
    measureStart();
    if (
      measure.width > 0 &&
      folded.items.length > 0 &&
      start.scrollWidth > start.clientWidth + 1
    )
      setExtra({ key, buttons: lost + 1 });
    // Re-check whenever a fold input changes (the key covers the verbs and the
    // measured slot, the counts what the fold left) and after each button
    // given up (lost), so the loop ends once nothing overflows or none is left.
  }, [
    measureStart,
    measure.width,
    folded.items.length,
    folded.more.length,
    layout?.nameBox,
    key,
    lost,
  ]);
  const gated = items.find((item) => isUnavailable(item.disabledReason));
  const { note, describedBy } = useDisabledReasonNote(
    gated?.disabledReason,
    "sys-actions-reason",
  );
  const noted = folded.items.map((item) =>
    item === gated
      ? { ...item, describedBy: describedBy["aria-describedby"] }
      : item,
  );
  const classes = ["sys-actions", "sys-actions--dock"];
  if (center) classes.push("sys-actions--dock-center");
  if (grip) classes.push("sys-actions--dock-grip");
  return (
    <>
      {note}
      <div
        ref={root}
        className={classes.join(" ")}
        role="group"
        aria-label={ariaLabel}
      >
        {grip ? (
          <button
            type="button"
            className="sys-actions-grip"
            aria-label="Inspect"
            title={titleOf({ id: "inspect" })}
            onClick={() => onVerb("inspect")}
          />
        ) : null}
        <div
          ref={startRef}
          className="sys-dock-slot sys-dock-slot--start"
          style={
            layout?.nameBox
              ? ({ "--dock-name-box": `${layout.nameBox}px` } as CSSProperties)
              : undefined
          }
        >
          <DockNameContext.Provider
            value={measure.nameNatural > 0 && layout?.nameBox === null}
          >
            {leading}
          </DockNameContext.Provider>
          <Items look="dock" items={noted} more={[]} onVerb={onVerb} />
          {folded.more.length > 0 ? (
            <MoreMenu
              look="dock"
              rows={folded.more}
              onVerb={onVerb}
              request={moreRequest}
              moreOnMount={moreOnMount}
            />
          ) : null}
        </div>
        {center ? <div className="sys-dock-slot">{center}</div> : null}
        <div className="sys-dock-slot sys-dock-slot--end">
          {primary ? (
            <PrimaryButton look="dock" item={primary} onVerb={onVerb} />
          ) : null}
          {trailing}
        </div>
      </div>
    </>
  );
}

function Floating({
  placement,
  leading,
  items,
  more = [],
  primary,
  trailing,
  ariaLabel,
  onVerb,
  moreRequest,
}: FormProps & {
  placement: Extract<ActionBarPlacement, { form: "floating" }>;
}) {
  const barRef = useRef<HTMLDivElement>(null);
  const rowRef = useRef<HTMLDivElement>(null);
  useBarFocusRescue(barRef);
  const shape = `${leading ? 1 : 0}${trailing ? 1 : 0}${primary?.id ?? ""}`;
  const avail = placement.avail;
  const fold = useFloatingFold({ row: rowRef, items, more, avail, shape });
  useAnchoredPanel(
    barRef,
    {
      reason: "The Action bar floats beside its selection",
      ref: placement.anchorRef,
      exclusion: placement.exclusion,
      moves: placement.moves,
      prefer: placement.prefer ?? "above",
      clearTop: placement.clearTop,
      clearStart: placement.clearStart,
      rect: placement.rect,
      placer: placement.placer,
    },
    true,
  );
  return (
    <div
      ref={barRef}
      className={
        placement.pinned
          ? "sys-actions sys-actions--floating sys-actions--pinned"
          : "sys-actions sys-actions--floating"
      }
      role="group"
      aria-label={ariaLabel}
    >
      <div className="sys-actions-row" ref={rowRef}>
        {leading}
        <Items
          look="floating"
          items={fold.items}
          more={fold.more}
          onVerb={onVerb}
          moreRequest={moreRequest}
        />
        {primary ? (
          <PrimaryButton look="floating" item={primary} onVerb={onVerb} />
        ) : null}
        {trailing ? (
          <span className="sys-actions-trailing">{trailing}</span>
        ) : null}
      </div>
      {fold.note}
    </div>
  );
}

/** The dock's leading slot: the selected object's icon and short name (max 96 px). */
export function SelectionObject({
  icon,
  name,
}: {
  icon: SystemIconName;
  name: string;
}) {
  const hidden = useContext(DockNameContext);
  return (
    <span
      className={
        hidden
          ? "sys-actions-object sys-actions-object--hidden"
          : "sys-actions-object"
      }
      title={name}
    >
      <SystemIcon name={icon} size={16} />
      <span className="sys-actions-object-name">{name}</span>
    </span>
  );
}

export function SelectionCount({ count }: { count: number }) {
  return (
    <span className="sys-actions-count">
      <span aria-hidden="true">{count}</span>
      <span className="sr-only">{count} selected</span>
    </span>
  );
}

/**
 * The one Action bar (design-system element 7) in its three forms. It draws
 * the items it is given in the order given and branches on nothing but the
 * form; which verbs a selection gets is `resolveBar`'s answer.
 */
export function ActionBar({
  placement,
  ariaLabel = "Actions",
  ...rest
}: ActionBarProps) {
  const props = { ...rest, ariaLabel };
  if (placement.form === "floating")
    return <Floating {...props} placement={placement} />;
  return placement.form === "dock" ? (
    <Dock {...props} />
  ) : (
    <Inline {...props} />
  );
}
