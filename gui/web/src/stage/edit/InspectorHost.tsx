import {
  type FocusEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
  type RefCallback,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { revealAnchor } from "../../commands/timelineReveal";
import { clipBleedSession } from "../../edit/clipBleedSession";
import { useTriggerLayoutEffect } from "../../hooks/useTriggerEffect";
import { SelectionSheetBody } from "../../inspector/SelectionSheetBody";
import { useCrampedSheet } from "../../stages/edit/useCrampedSheet";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import type { BarId } from "../../system/editActionSets";
import {
  type InspectorHistory,
  type InspectorSection,
  InspectorSheet,
} from "../../system/InspectorSheet";
import {
  cardFits,
  type InspectorBounds,
  type InspectorDetent,
  type InspectorRect,
  placeCardAtRoot,
  scaledMinBlock,
} from "../../system/inspectorSheetMath";
import { useRangeFieldsVisible } from "../../timeline/rangeFieldPlan";
import { areaRects } from "../../ui/anchoredPlacement";
import { isCrampedAtLargeText } from "../../ui/crampedScreen";
import { openerControl } from "../../ui/pressedControl";
import { rootFontPx } from "../../ui/rootFont";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { useStyleObserver } from "../../ui/useStyleObserver";
import { useHistoryControls } from "../frame/useHistoryControls";
import { CommentPopover } from "./CommentPopover";
import { commentTarget } from "./commentSections";
import { compactTarget } from "./compactTarget";
import { EditActionBar } from "./EditActionBar";
import { useEnvelopePointSections } from "./envelopePointSections";
import { focusFirstControl } from "./inspectorFocus";
import { type InspectorHeading, inspectorHeading } from "./inspectorHeading";
import { rangeSection } from "./rangeSection";
import { useSelectionSections } from "./selectionSections";
import { timelineCorner } from "./timelineCorner";
import type { InspectorOpen, InspectorShell } from "./useInspectorOpen";
import {
  appliedMuteLocator,
  bandLocator,
  scriptLocator,
  scriptRevealKey,
  useKeepTargetClear,
} from "./useKeepTargetClear";
import { useRevealEditedLane } from "./useRevealEditedLane";
import { useSelectionAnchor } from "./useSelectionAnchor";

/**
 * Focus belongs to the host (design system 9a): on open it remembers where it
 * was and moves into the first control (the dialog when that control takes text); when the Inspector goes (Esc, Close, a
 * new selection, the phone sheet dismissed) it returns to that opener unless
 * the user has already put it somewhere else.
 */
function useInspectorFocus(box: RefObject<HTMLElement | null>, ready: boolean) {
  const opener = useRef<HTMLElement | null>(null);
  const entered = useRef(false);
  const captured = useRef(false);
  const preserveOutsideFocus = useRef(false);
  const dismissal = useRef<{
    pointerId: number;
    control: HTMLButtonElement;
    owner: HTMLElement;
    fallback: HTMLElement | null;
    clicked: boolean;
  } | null>(null);
  const onPointerDownCapture = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      dismissal.current = null;
      const control = (event.target as Element).closest<HTMLButtonElement>(
        "button.dialog-close",
      );
      const owner = document.activeElement;
      if (
        event.button !== 0 ||
        !control ||
        !control.closest(".sys-inspector-header, .sys-inspector-dock") ||
        !box.current?.contains(control) ||
        !(owner instanceof HTMLElement) ||
        !box.current.contains(owner)
      )
        return;
      dismissal.current = {
        pointerId: event.pointerId,
        control,
        owner,
        fallback: null,
        clicked: false,
      };
    },
    [box],
  );
  const onBlurCapture = useCallback(
    (event: FocusEvent<HTMLElement>) => {
      const receipt = dismissal.current;
      const next = event.relatedTarget;
      if (
        !receipt ||
        !(next instanceof HTMLElement) ||
        !next.isConnected ||
        event.target !== receipt.owner ||
        !next.contains(box.current)
      )
        return;
      receipt.fallback = next;
    },
    [box],
  );
  const onClickCapture = useCallback((event: MouseEvent<HTMLElement>) => {
    const receipt = dismissal.current;
    const target = (event.target as Element).closest<HTMLButtonElement>(
      "button.dialog-close",
    );
    if (
      !receipt ||
      event.detail === 0 ||
      target !== receipt.control ||
      !receipt.fallback ||
      ("pointerId" in event.nativeEvent &&
        event.nativeEvent.pointerId !== receipt.pointerId)
    ) {
      dismissal.current = null;
      return;
    }
    receipt.clicked = true;
  }, []);
  const onPointerCancelCapture = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (dismissal.current?.pointerId === event.pointerId)
        dismissal.current = null;
    },
    [],
  );
  const onKeyDownCapture = useCallback(() => {
    dismissal.current = null;
  }, []);
  const close = useCallback(() => {
    const receipt = dismissal.current;
    dismissal.current = null;
    const now = document.activeElement;
    const ownsFocus = box.current?.contains(now) ?? false;
    const matchedPointerDismissal =
      receipt?.clicked === true && receipt.fallback === now;
    const was = opener.current;
    if ((ownsFocus || matchedPointerDismissal) && was?.isConnected)
      was.focus({ preventScroll: true });
    else if (
      now instanceof HTMLElement &&
      now !== document.body &&
      !box.current?.contains(now)
    )
      preserveOutsideFocus.current = true;
  }, [box]);
  useEffect(() => {
    if (!captured.current) {
      captured.current = true;
      opener.current = openerControl();
    }
    return () => {
      const was = opener.current;
      const now = document.activeElement;
      if (
        !preserveOutsideFocus.current &&
        was?.isConnected &&
        (now === document.body ||
          (now instanceof HTMLElement && now.contains(was)))
      )
        was.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => {
    if (!ready || entered.current) return;
    const active = document.activeElement;
    const was = opener.current;
    if (
      was
        ? active !== was &&
          active !== document.body &&
          !(active instanceof HTMLElement && active.contains(was))
        : active !== document.body
    )
      return;
    entered.current = true;
    if (active?.closest(".ui-toast, .ui-toast-region--app")) return;
    if (box.current) focusFirstControl(box.current);
  }, [ready, box]);
  return {
    close,
    onBlurCapture,
    onClickCapture,
    onKeyDownCapture,
    onPointerCancelCapture,
    onPointerDownCapture,
  };
}

function useBodySections(
  rangeActionsInSheet: boolean,
  barShown = false,
): readonly InspectorSection[] {
  const { selection, rangeArmed } = useDaw((s) => ({
    selection: s.selection,
    rangeArmed: s.rangeArmed,
  }));
  const showRange = useRangeFieldsVisible({ sheet: true }, selection);
  const envelope = useEnvelopePointSections(selection);
  const rebuilt = useSelectionSections(
    selection,
    rangeActionsInSheet,
    barShown,
  );
  const legacy = useMemo(
    () => [
      {
        id: "body",
        rows: [
          {
            id: "body",
            control: (
              <div className="edit-inspector-body">
                <SelectionSheetBody rangeActionsInSheet={rangeActionsInSheet} />
              </div>
            ),
          },
        ],
      },
    ],
    [rangeActionsInSheet],
  );
  // The draft and its committed range share the same fields when a track was selected.
  if (rangeActionsInSheet && rangeArmed && selection?.kind === "track")
    return legacy;
  if (rebuilt) return rebuilt;
  if (!envelope) return legacy;
  return rangeActionsInSheet && showRange
    ? [...envelope, rangeSection]
    : envelope;
}

const rounded = (rect: InspectorRect): InspectorRect => ({
  x: Math.round(rect.x),
  y: Math.round(rect.y),
  width: Math.round(rect.width),
  height: Math.round(rect.height),
});

type Placement = {
  anchor: InspectorRect;
  bounds: InspectorBounds;
  keepClear: readonly InspectorRect[];
};

const sameRect = (a: InspectorRect | undefined, b: InspectorRect | undefined) =>
  a === b ||
  (a !== undefined &&
    b !== undefined &&
    a.x === b.x &&
    a.y === b.y &&
    a.width === b.width &&
    a.height === b.height);

const samePlacement = (a: Placement | null, b: Placement) =>
  a != null &&
  a.bounds.width === b.bounds.width &&
  a.bounds.height === b.bounds.height &&
  sameRect(a.anchor, b.anchor) &&
  a.keepClear.length === b.keepClear.length &&
  a.keepClear.every((rect, i) => sameRect(rect, b.keepClear[i]));

function relativeRect(rect: DOMRect, frame: DOMRect): InspectorRect {
  return {
    x: rect.left - frame.left,
    y: rect.top - frame.top,
    width: rect.width,
    height: rect.height,
  };
}

const PICK_SELECTOR = '[data-hit-kind="bleed-attenuation"]';

/** The part of `rect` inside every box, or null when nothing of it is left. */
function clippedToBoxes(
  rect: DOMRect,
  clips: readonly DOMRect[],
): DOMRect | null {
  const left = Math.max(rect.left, ...clips.map((c) => c.left));
  const top = Math.max(rect.top, ...clips.map((c) => c.top));
  const right = Math.min(rect.right, ...clips.map((c) => c.right));
  const bottom = Math.min(rect.bottom, ...clips.map((c) => c.bottom));
  return right > left && bottom > top
    ? new DOMRect(left, top, right - left, bottom - top)
    : null;
}

function Card({
  sheet,
  heading,
  root,
  keepCornerClear,
}: {
  sheet: InspectorOpen;
  heading: InspectorHeading;
  root: HTMLElement | null;
  keepCornerClear: boolean;
}) {
  const selection = useDaw((s) => s.selection);
  const threadId = useDaw((s) =>
    s.selection?.kind === "comment" &&
    commentTarget(s.selection, s.project) === "thread"
      ? s.selection.id
      : null,
  );
  const popoverId = sheet.rangeActionsInSheet ? null : threadId;
  const anchor = useSelectionAnchor(root, selection, true);
  useLayoutEffect(() => {
    if (root) revealAnchor(anchor.ref.current);
  }, [root, anchor.ref]);
  const [anchorTrackId, setAnchorTrackId] = useState<string | null>(null);
  useLayoutEffect(() => {
    setAnchorTrackId(
      selection?.kind === "clip"
        ? (anchor.ref.current?.closest<HTMLElement>(".lane-row")?.dataset
            .trackId ?? null)
        : null,
    );
  }, [selection, anchor.ref, anchor.moves]);
  useRevealEditedLane(anchorTrackId);
  const box = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [placement, setPlacement] = useState<Placement | null>(null);
  const getCorner = useCallback(
    () => (keepCornerClear ? timelineCorner(root) : null),
    [keepCornerClear, root],
  );
  const bleedSelected = selection?.kind === "bleedAttenuation";
  // Read only to re-measure when the picks change.
  const bleedSnapshot = useSyncExternalStore(
    clipBleedSession.subscribe,
    clipBleedSession.getSnapshot,
    clipBleedSession.getSnapshot,
  );
  const bleedBandsVisible =
    bleedSelected ||
    (selection?.kind === "clip" &&
      bleedSnapshot?.occurrence.clipId === selection.id &&
      bleedSnapshot.occurrence.trackId === selection.trackId &&
      bleedSnapshot.read.state === "ready");
  const getPicks = useCallback(
    () =>
      bleedBandsVisible && root
        ? [...root.querySelectorAll<HTMLElement>(PICK_SELECTOR)].filter(
            (pick) => !pick.closest("[data-range-armed]"),
          )
        : [],
    [bleedBandsVisible, root],
  );
  const measure = useCallback(() => {
    if (!root) return;
    const frame = root.getBoundingClientRect();
    const target =
      root.querySelector<HTMLElement>(".sys-actions--floating") ??
      anchor.ref.current;
    const controls = target?.getBoundingClientRect() ?? null;
    const next: Placement = {
      bounds: {
        width: Math.round(frame.width),
        height: Math.round(frame.height),
      },
      // Armed with nothing selected there is no object to sit beside: the bottom edge.
      anchor: rounded(
        controls
          ? relativeRect(controls, frame)
          : { x: frame.width / 2, y: frame.height, width: 0, height: 0 },
      ),
      keepClear: [
        ...areaRects([getCorner()]).map((rect) => relativeRect(rect, frame)),
        ...getPicks().flatMap((pick) => {
          const lanes = pick.closest(".timeline-scroll");
          const clipped = clippedToBoxes(pick.getBoundingClientRect(), [
            frame,
            ...(lanes ? [lanes.getBoundingClientRect()] : []),
          ]);
          return clipped ? [rounded(relativeRect(clipped, frame))] : [];
        }),
      ],
    };
    setPlacement((was) => (samePlacement(was, next) ? was : next));
  }, [root, anchor.ref, getCorner, getPicks]);
  useTriggerLayoutEffect(() => {
    measure();
    const onScroll = (event: Event) => {
      if (event.target instanceof Node && box.current?.contains(event.target))
        return;
      measure();
    };
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [measure, anchor.moves, anchor.visible, bleedSnapshot]);
  useResizeObserver(
    [root, getCorner, () => getCorner()?.parentElement, getPicks],
    measure,
  );
  useStyleObserver(
    () => root,
    () => [root?.querySelector(".sys-actions--floating")],
    measure,
  );
  const history = useTakeoverHistory();
  const takeover =
    placement !== null &&
    (!cardFits(placement.bounds.height, scaledMinBlock(rootFontPx())) ||
      (bleedBandsVisible && anchor.visible && picksCovered(placement)));
  // The takeover has no Action bar beside it, so the sheet keeps the verbs.
  const sections = useBodySections(sheet.rangeActionsInSheet, !takeover);
  // The card hides while its anchor is out of view; the Action bar stays, pinned at the edge.
  const shown =
    placement !== null &&
    (anchor.visible || selection === null || anchor.resolvingRange);
  const focus = useInspectorFocus(popoverId ? panel : box, shown);
  const hadPopover = useRef(false);
  useEffect(() => {
    if (
      hadPopover.current &&
      !popoverId &&
      document.activeElement === document.body &&
      box.current
    )
      focusFirstControl(box.current);
    hadPopover.current = popoverId !== null;
  }, [popoverId]);
  const close = () => {
    focus.close();
    sheet.close();
  };
  let card: ReactNode = null;
  if (popoverId) {
    if (placement)
      card = (
        <CommentPopover
          commentId={popoverId}
          anchor={anchor}
          root={root}
          panelRef={panel}
          away={!shown}
          onClose={close}
        />
      );
  } else if (placement) {
    card = !takeover ? (
      <InspectorSheet
        form="card"
        {...heading}
        label="Inspector"
        sections={sections}
        anchor={placement.anchor}
        bounds={placement.bounds}
        keepClear={placement.keepClear}
        onClose={close}
      />
    ) : (
      <InspectorSheet
        form="takeover"
        {...heading}
        history={history}
        label="Inspector"
        sections={sections}
        onClose={close}
      />
    );
  }
  return (
    <div
      ref={box}
      className="edit-inspector-slot"
      hidden={!shown}
      onBlurCapture={focus.onBlurCapture}
      onClickCapture={focus.onClickCapture}
      onKeyDownCapture={focus.onKeyDownCapture}
      onPointerCancelCapture={focus.onPointerCancelCapture}
      onPointerDownCapture={focus.onPointerDownCapture}
    >
      {card}
    </div>
  );
}

/** Whether the card, placed as the sheet will place it, still lies over a keep-clear area. */
function picksCovered({ anchor, bounds, keepClear }: Placement) {
  return placeCardAtRoot(anchor, bounds, keepClear, rootFontPx()).covered;
}

const FIELD_VERBS: ReadonlySet<BarId> = new Set([
  "fixText",
  "adjustBounds",
  "fade",
  "moveToTrack",
  "angle",
]);
/** The room half needs to hold the dock and a few fields, in rem so large text asks for more. */
const DOCK_ROOM_REM = 26.25;
const SHEET_FULL = 0.92;
const MIN_PHONE_FIELD_REM = 2.5;

function Phone({
  sheet,
  heading,
  dockClear,
}: {
  sheet: InspectorOpen;
  heading: InspectorHeading;
  dockClear: boolean;
}) {
  const [detent, setDetent] = useState<InspectorDetent>("half");
  const findOpen = useDaw((s) => s.chrome.transcriptFindReplaceOpen);
  const finding = useDawStore(
    (s) => s.chrome.transcriptFindReplaceOpen && s.editSurface === "text",
  );
  const [movedInFind, setMovedInFind] = useState(false);
  if (!findOpen && movedInFind) setMovedInFind(false);
  const shownDetent = finding && !movedInFind ? "dock" : detent;
  const moveTo = (next: InspectorDetent) => {
    chosen.current = true;
    if (finding) setMovedInFind(true);
    setDetent(next);
  };
  const [tight, setTight] = useState(false);
  const history = useTakeoverHistory();
  const [slotTooShort, setSlotTooShort] = useState(false);
  const cramped = useCrampedSheet(isCrampedAtLargeText);
  const chosen = useRef(false);
  const box = useRef<HTMLDivElement>(null);
  const fullChrome = useRef<{
    name: string;
    rootPx: number;
    width: number;
    height: number;
  } | null>(null);
  const fullBody = useCallback(
    () =>
      box.current?.querySelector<HTMLElement>(
        '.sys-inspector--phone[data-detent="full"]:not([data-dragging]) .sys-inspector-scroll',
      ),
    [],
  );
  // Read once, from the phone sheet's first mount, so the slot can still be
  // measured after the takeover has replaced that sheet.
  const [lanes, setLanes] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const parent =
      box.current?.querySelector<HTMLElement>(".sys-inspector")?.offsetParent;
    setLanes(parent instanceof HTMLElement ? parent : null);
  }, []);
  const fit = useCallback(() => {
    const room = lanes?.clientHeight ?? 0;
    const rootPx = rootFontPx();
    const width = lanes?.clientWidth ?? 0;
    const fullHeight = room * SHEET_FULL;
    const short = fullHeight < DOCK_ROOM_REM * rootPx;
    const body = fullBody();
    const surface = body?.closest(".sys-inspector--phone");
    // After the dock is hidden, a wrapped heading can still clip a field.
    // Keep that measurement while full-screen at the same width.
    if (short && tight && body && surface) {
      fullChrome.current = {
        name: heading.name,
        rootPx,
        width,
        height: surface.getBoundingClientRect().height - body.clientHeight,
      };
    }
    const measured = fullChrome.current;
    const needsFieldRoom =
      short &&
      tight &&
      measured?.name === heading.name &&
      measured.rootPx === rootPx &&
      measured.width === width &&
      fullHeight - measured.height < MIN_PHONE_FIELD_REM * rootPx;
    setTight(short);
    setSlotTooShort(
      room > 0 && (fullHeight < scaledMinBlock(rootPx) || needsFieldRoom),
    );
    if (room > 0 && !chosen.current) setDetent(short ? "full" : "half");
  }, [fullBody, heading.name, lanes, tight]);
  useLayoutEffect(fit, [fit]);
  useResizeObserver([lanes, fullBody], fit);
  // Only once the slot is found: the takeover leaves no phone sheet to read it from.
  const takeover = slotTooShort || (cramped && lanes !== null);
  const dockShown = !(shownDetent === "full" && tight);
  // A verb that opens the Inspector's fields (Fix text on a chapter, Adjust
  // bounds, a track's Level) raises a sheet resting on its dock, and the field
  // takes focus.
  const [focusFields, setFocusFields] = useState(false);
  const raiseForFields = (id: BarId) => {
    const fields = FIELD_VERBS.has(id);
    if (!fields && id !== "level") return;
    moveTo(shownDetent === "dock" ? "half" : shownDetent);
    // Level puts focus on its own field (openTrackLevel in commands/editVerbs.ts).
    if (fields) setFocusFields(true);
  };
  useEffect(() => {
    if (!focusFields) return;
    setFocusFields(false);
    if (box.current) focusFirstControl(box.current);
  }, [focusFields]);
  const sections = useBodySections(
    sheet.rangeActionsInSheet,
    dockShown && !takeover,
  );
  const focus = useInspectorFocus(box, true);
  const closeInspector = () => {
    focus.close();
    sheet.close();
  };
  return (
    <div
      ref={box}
      className="edit-inspector-slot"
      onBlurCapture={focus.onBlurCapture}
      onClickCapture={focus.onClickCapture}
      onKeyDownCapture={focus.onKeyDownCapture}
      onPointerCancelCapture={focus.onPointerCancelCapture}
      onPointerDownCapture={focus.onPointerDownCapture}
    >
      {takeover ? (
        <InspectorSheet
          form="takeover"
          {...heading}
          history={history}
          label="Inspector"
          sections={sections}
          onClose={closeInspector}
        />
      ) : (
        <InspectorSheet
          form="phone"
          {...heading}
          label="Inspector"
          sections={sections}
          dock={
            dockShown
              ? (atRest) => (
                  <EditActionBar
                    form="dock"
                    root={null}
                    inInspector
                    clear={dockClear}
                    onRan={raiseForFields}
                    onClose={atRest ? closeInspector : undefined}
                  />
                )
              : null
          }
          detent={shownDetent}
          onDetentChange={moveTo}
          onDismiss={sheet.dismiss}
          onClose={closeInspector}
        />
      )}
    </div>
  );
}

/**
 * Mounts the Inspector sheet (design system 9a) for the Edit stage: a card
 * beside the selection on the desktop and the tablet, a bottom sheet with the
 * Action bar as its dock on the phone (dock, half and full detents). Each kind's body is the legacy one, as one section of the frame,
 * until it is rebuilt from Scrub fields.
 */
export function InspectorHost({
  shell,
  sheet,
  root,
  regionRef,
}: {
  shell: InspectorShell;
  sheet: InspectorOpen;
  root: HTMLElement | null;
  regionRef: RefCallback<HTMLDivElement>;
}) {
  const { selection, project, hit, rangeArmed, dragging } = useDaw((s) => ({
    selection: s.selection,
    project: s.project,
    hit: s.selectionHit,
    rangeArmed: s.rangeArmed,
    dragging: s.timelineDragging,
  }));
  const heading = inspectorHeading(selection, project);
  const target =
    !rangeArmed && project ? compactTarget(project, selection, hit) : null;
  const headerYields = useKeepTargetClear(
    shell === "phone" && sheet.open
      ? (target?.locate ??
          bandLocator(selection) ??
          appliedMuteLocator(selection) ??
          scriptLocator(selection))
      : null,
    dragging,
    scriptRevealKey(selection),
  );
  if (!sheet.open) return null;
  return (
    <div ref={regionRef} className="edit-inspector-region">
      {shell === "phone" ? (
        <Phone sheet={sheet} heading={heading} dockClear={headerYields} />
      ) : (
        <Card
          sheet={sheet}
          heading={heading}
          root={root}
          keepCornerClear={shell === "tablet"}
        />
      )}
    </div>
  );
}

/** Undo and Redo for the full-screen Inspector, which covers the app header. */
function useTakeoverHistory(): InspectorHistory | undefined {
  const { history, onUndo, onRedo } = useHistoryControls();
  return history ? { ...history, onUndo, onRedo } : undefined;
}
