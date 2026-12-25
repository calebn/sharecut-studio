import {
  type RefObject,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useShallow } from "zustand/react/shallow";
import { scrollerOf } from "../../commands/timelineReveal";
import { useDawStore } from "../../state/dawStore";
import type { Selection } from "../../types/project";
import {
  type AnchorRect,
  areaRects,
  type PanelPlacer,
  visualViewportBox,
} from "../../ui/anchoredPlacement";
import { anchorLost, type Pin, pinOf } from "../../ui/anchorPin";
import type { AnchorExclusion } from "../../ui/useAnchoredPanel";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { timelineChromeBottom } from "../../utils/timelineChrome";
import { timelineHeaderOffsetWidth } from "../../utils/timelineViewport";
import {
  scriptChromeBoxes,
  scriptRegion,
  scriptSelectionBox,
  scriptWordAt,
} from "./scriptBarAnchor";
import { placeClearOfExclusion, placeScriptBar } from "./scriptBarPlacement";
import { timelineCorner } from "./timelineCorner";

const esc = (value: string) => CSS.escape(value);

function laneOf(root: ParentNode, trackId: string | undefined) {
  return (
    (trackId
      ? root.querySelector<HTMLElement>(
          `.lane-row[data-track-id="${esc(trackId)}"]`,
        )
      : null) ?? root.querySelector<HTMLElement>(".lane-row[data-track-id]")
  );
}

/**
 * What the anchor must stay inside: the scroller it lives in (the timeline's, less
 * its sticky track headers and ruler; the Script pane's for a word), clipped to
 * the visual viewport. An anchor in no scroller answers to the viewport alone.
 */
function pinBox(node: HTMLElement): AnchorRect {
  const vv = visualViewportBox();
  const box = {
    left: vv.left,
    top: vv.top,
    right: vv.left + vv.width,
    bottom: vv.top + vv.height,
  };
  const scroll = scrollerOf(node);
  if (!scroll) return box;
  const rect = scroll.getBoundingClientRect();
  // The client box, so an anchor under a scrollbar is out of it.
  const width = scroll.clientWidth || rect.width;
  const height = scroll.clientHeight || rect.height;
  const timeline = scroll.matches(".timeline-scroll");
  // The ruler, the camera shots, the overlays and the marker lane are sticky: what
  // they hold never scrolls up under the chrome, so only an anchor in a track's lane
  // answers to the chrome's bottom edge.
  const inChrome =
    node.closest(".timeline-ruler, .shot-lane, .overlay-lane, .marker-lane") !==
    null;
  return {
    left: Math.max(
      box.left,
      rect.left + (timeline ? timelineHeaderOffsetWidth(scroll) : 0),
    ),
    top: Math.max(
      box.top,
      rect.top,
      timeline && !inChrome ? timelineChromeBottom(scroll) : 0,
    ),
    right: Math.min(box.right, rect.left + (scroll.clientLeft || 0) + width),
    bottom: Math.min(box.bottom, rect.top + (scroll.clientTop || 0) + height),
  };
}

type Measure = Pin & { readonly lost: boolean };

function measureNode(node: HTMLElement): Measure {
  const rect = node.getBoundingClientRect();
  const box = pinBox(node);
  // Only an anchor inside a scroller can be told from one the page has not
  // drawn yet; every selectable node lives in one.
  const lost = scrollerOf(node) !== null && anchorLost(rect, box);
  return { ...pinOf(rect, box), lost };
}

function findSelectionAnchor(
  root: ParentNode,
  selection: Selection,
): HTMLElement | null {
  if (selection === null) return null;
  const timeline = () =>
    root.querySelector<HTMLElement>(".timeline-area") ??
    root.querySelector<HTMLElement>(".edit-timeline-col");
  switch (selection.kind) {
    case "transcriptRange":
      return (
        scriptWordAt(
          root,
          selection,
          Math.min(selection.startWordIndex, selection.endWordIndex),
        ) ?? laneOf(root, selection.trackId)
      );
    case "range": {
      for (const id of selection.target.track_ids) {
        const overlay = root.querySelector<HTMLElement>(
          `.lane-row[data-track-id="${esc(id)}"] .lane-inner > .range-overlay`,
        );
        if (overlay) return overlay;
      }
      return laneOf(root, selection.target.track_ids[0]);
    }
    case "clip": {
      const ids = selection.ids ?? [selection.id];
      for (const id of ids) {
        const block = root.querySelector<HTMLElement>(
          `[data-clip-id="${esc(id)}"]`,
        );
        if (block) return block;
      }
      return laneOf(root, selection.trackId);
    }
    case "pending":
      return (
        root.querySelector<HTMLElement>(
          `[data-pending-id="${esc(selection.id)}"]`,
        ) ?? laneOf(root, selection.trackId)
      );
    case "comment":
      return (
        root.querySelector<HTMLElement>(
          `[data-hit-kind="comment"][data-hit-id="${esc(selection.id)}"]`,
        ) ?? timeline()
      );
    case "appliedMute":
      return (
        root.querySelector<HTMLElement>(
          `.lane-row[data-track-id="${esc(selection.trackId)}"] [data-applied-mute-id="${esc(selection.id)}"]`,
        ) ??
        root.querySelector<HTMLElement>(
          `[data-applied-mute-id="${esc(selection.id)}"]`,
        ) ??
        laneOf(root, selection.trackId)
      );
    case "shot":
      return (
        root.querySelector<HTMLElement>(
          `[data-shot-id="${esc(selection.id)}"]`,
        ) ?? timeline()
      );
    case "overlay":
      return (
        root.querySelector<HTMLElement>(
          `.overlay-lane [data-clip-id="${esc(selection.id)}"]`,
        ) ?? timeline()
      );
    case "seam":
    case "bleedAttenuation":
    case "track":
    case "envelope":
    case "envelopePoint":
      return laneOf(root, selection.trackId) ?? timeline();
    default:
      return timeline();
  }
}

type SelectionAnchor = {
  readonly ref: RefObject<HTMLElement | null>;
  readonly exclusion: AnchorExclusion;
  readonly moves: readonly unknown[];
  readonly clearTop: () => number;
  readonly placer: PanelPlacer | null;
  readonly avail: number | null | undefined;
  /** Where the pinned bar's room begins: the right edge of the sticky track headers, 0 while attached. */
  readonly clearStart: () => number;
  /** False until the anchor is found and while its node is detached. */
  readonly present: boolean;
  /** True while the anchor has scrolled wholly out of its box. */
  readonly pinned: boolean;
  /** Where to place a bar against: fresh on every call, never off screen. */
  readonly rect: () => AnchorRect | null;
  /** Layout has not yet located the anchor after entering range selection. */
  readonly resolvingRange: boolean;
  /** The anchor is found and inside its box; the Inspector card hides otherwise. */
  readonly visible: boolean;
};

export function useSelectionAnchor(
  root: HTMLElement | null,
  selection: Selection,
  enabled: boolean,
  /** The box the bar may use when it must clear the header; the root by default. */
  within: HTMLElement | null = root,
): SelectionAnchor {
  const ref = useRef<HTMLElement | null>(null);
  const excludeRef = useRef<HTMLElement | null>(null);
  const findExcludeRef = useRef<HTMLElement | null>(null);
  const withinRef = useRef<HTMLElement | null>(null);
  const [state, setState] = useState({ pinned: false, lost: false });
  const rangeSelected = selection?.kind === "range";
  const [located, setLocated] = useState<{
    node: HTMLElement | null;
    forRange: boolean;
  }>({ node: null, forRange: false });
  const { node } = located;
  const [excluded, setExcluded] = useState<HTMLElement | null>(null);
  const [findExcluded, setFindExcluded] = useState<HTMLElement | null>(null);
  const { project, zoomPxPerSec } = useDawStore(
    useShallow((s) => ({ project: s.project, zoomPxPerSec: s.zoomPxPerSec })),
  );

  useLayoutEffect(() => {
    const resolve = () => {
      const found =
        enabled && root ? findSelectionAnchor(root, selection) : null;
      ref.current = found;
      const script =
        found?.closest(".sys-script") ??
        root?.querySelector<HTMLElement>(".sys-script") ??
        null;
      const header =
        selection?.kind === "transcriptRange" &&
        found?.matches(".sys-script-word")
          ? (found
              .closest(".sys-script")
              ?.querySelector<HTMLElement>(".sys-script-header") ?? null)
          : null;
      const find =
        enabled && root
          ? (script?.querySelector<HTMLElement>(".sys-edit-find") ?? null)
          : null;
      excludeRef.current = header;
      findExcludeRef.current = find;
      withinRef.current = within;
      setExcluded(header);
      setFindExcluded(find);
      setHint(
        found?.closest(".sys-script")?.querySelector(".sys-coach-tip--at") ??
          null,
      );
      setLocated((was) =>
        was.node === found && was.forRange === rangeSelected
          ? was
          : { node: found, forRange: rangeSelected },
      );
    };
    resolve();
    if (!enabled || !root || typeof MutationObserver === "undefined") return;
    let frame = 0;
    const observer = new MutationObserver(() => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        resolve();
      });
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [root, within, selection, rangeSelected, enabled, project, zoomPxPerSec]);

  const [hint, setHint] = useState<Element | null>(null);
  const [held, setHeld] = useState(false);
  const heldRef = useRef(false);
  heldRef.current = held;
  useLayoutEffect(() => {
    const script = node?.closest(".sys-script");
    if (!script || typeof MutationObserver === "undefined") {
      setHeld(false);
      return;
    }
    const read = () => setHeld(script.hasAttribute("data-handle-grabbed"));
    read();
    const observer = new MutationObserver(read);
    observer.observe(script, {
      attributes: true,
      attributeFilter: ["data-handle-grabbed"],
    });
    return () => observer.disconnect();
  }, [node]);

  const [hintShift, setHintShift] = useState(0);
  const moves = useMemo(
    () => [
      zoomPxPerSec,
      node,
      selection,
      excluded,
      findExcluded,
      root,
      held,
      hint,
      hintShift,
    ],
    [
      zoomPxPerSec,
      node,
      selection,
      excluded,
      findExcluded,
      root,
      held,
      hint,
      hintShift,
    ],
  );

  // The pin is the bounds math; the observer and the scroll listeners only say
  // when to redo it, since the observer's root (the window) misses the sticky
  // ruler and track headers.
  const remeasure = useCallback(() => {
    const next =
      node?.isConnected === true
        ? measureNode(node)
        : { pinned: false, lost: false };
    setState((was) =>
      was.pinned === next.pinned && was.lost === next.lost
        ? was
        : { pinned: next.pinned, lost: next.lost },
    );
  }, [node]);
  useLayoutEffect(() => {
    remeasure();
    if (!node || !node.isConnected) return;
    let frame = 0;
    const schedule = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        remeasure();
      });
    };
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    const observer =
      typeof IntersectionObserver === "undefined"
        ? null
        : new IntersectionObserver(remeasure, { threshold: 0 });
    observer?.observe(node);
    return () => {
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      observer?.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [node, moves, remeasure]);
  // A scroller that moves or resizes with no window event (a column toggle,
  // the Inspector opening) changes the box without a scroll.
  useResizeObserver(
    () => (node ? scrollerOf(node) : null),
    remeasure,
    node !== null,
  );

  const exclusion = useMemo<AnchorExclusion>(
    () => ({
      elements: () => [
        excludeRef.current,
        findExcludeRef.current,
        timelineCorner(root),
      ],
      withinRef,
    }),
    [root],
  );

  const clearTop = useCallback(() => {
    const scroll = ref.current?.closest(".timeline-scroll");
    return scroll ? timelineChromeBottom(scroll) : 0;
  }, []);

  const clearStart = useCallback(() => {
    const el = ref.current;
    if (!el?.isConnected || !measureNode(el).pinned) return 0;
    const scroll = el.closest<HTMLElement>(".timeline-scroll");
    const header = scroll?.querySelector<HTMLElement>(".track-headers");
    return header ? header.getBoundingClientRect().right : 0;
  }, []);

  const selectionRef = useRef(selection);
  selectionRef.current = selection;
  const stableX = useRef<{ key: string; x: number } | null>(null);
  const lastSide = useRef<"below" | "above" | null>(null);
  const availRef = useRef<number | null>(null);
  const [avail, setAvail] = useState<number | null>(null);
  const placeInScript = useCallback<PanelPlacer>(
    (input) => {
      const first = ref.current;
      const current = selectionRef.current;
      if (!first?.isConnected || current?.kind !== "transcriptRange")
        return null;
      const region = scriptRegion(first, pinBox(first));
      const box = scriptSelectionBox(first, current, region);
      const tip = first
        .closest(".sys-script")
        ?.querySelector(".sys-coach-tip--at")
        ?.getBoundingClientRect();
      const hint =
        tip && tip.width > 0 && tip.height > 0
          ? {
              left: tip.left,
              top: tip.top,
              right: tip.right,
              bottom: tip.bottom,
            }
          : null;
      const pin = pinOf(
        hint
          ? {
              ...box,
              top: Math.min(box.top, hint.top),
              bottom: Math.max(box.bottom, hint.bottom),
            }
          : box,
        region,
      );
      const key = `${first.dataset.wordKey ?? ""}|${Math.round(region.left)}|${Math.round(region.right)}`;
      if (stableX.current?.key !== key) {
        const word = first.getBoundingClientRect();
        lastSide.current = null;
        stableX.current = {
          key,
          x: (word.left + word.right) / 2 - input.panel.width / 2,
        };
      }
      const { find: findBox, topChrome } = scriptChromeBoxes(first);
      const cornerEl = timelineCorner(root);
      const corner = cornerEl ? cornerEl.getBoundingClientRect() : null;
      const headers = root?.querySelector(".track-headers");
      const avoidStart = headers ? headers.getBoundingClientRect().right : 0;
      const width = Math.max(
        Number(input.element.dataset.naturalWidth) || 0,
        input.panel.width,
      );
      const panel = { ...input.panel, width };
      const doc = root?.ownerDocument;
      const above = doc
        ?.querySelector("header.sys-app-header-host")
        ?.getBoundingClientRect();
      const below = doc
        ?.querySelector('[aria-label="Player"]')
        ?.getBoundingClientRect();
      const stageTop = Math.max(
        input.viewport.top,
        above?.bottom ?? input.viewport.top,
      );
      const stageBottom = Math.min(
        input.viewport.top + input.viewport.height,
        below?.top ?? input.viewport.top + input.viewport.height,
      );
      const viewport =
        stageBottom > stageTop
          ? { ...input.viewport, top: stageTop, height: stageBottom - stageTop }
          : input.viewport;
      const placed = placeScriptBar({
        ...input,
        viewport,
        panel,
        selection: pin.rect,
        anchorLeft: stableX.current.x,
        avoidStart,
        pinned: pin.pinned || measureNode(first).pinned,
        region,
        corner,
        header: topChrome,
        avoid: [...(hint ? [box, hint] : [box]), ...(findBox ? [findBox] : [])],
        prefer: lastSide.current,
      });
      if (hint) {
        requestAnimationFrame(() => {
          const now = first
            .closest(".sys-script")
            ?.querySelector(".sys-coach-tip--at")
            ?.getBoundingClientRect();
          if (now && (now.top !== hint.top || now.left !== hint.left))
            setHintShift((n) => n + 1);
        });
      }
      if (placed.side === "above" || placed.side === "below")
        lastSide.current = placed.side;
      const next = width > placed.maxWidth ? Math.round(placed.maxWidth) : null;
      if (next !== availRef.current) {
        availRef.current = next;
        setAvail(next);
      }
      return { ...placed, covered: heldRef.current };
    },
    [root],
  );
  const scriptAnchored =
    enabled &&
    node?.isConnected === true &&
    selection?.kind === "transcriptRange" &&
    node.matches(".sys-script-word");

  const rect = useCallback(() => {
    const el = ref.current;
    if (!el?.isConnected) return null;
    const measured = measureNode(el);
    if (measured.lost) return null;
    const row = el.closest(".shot-lane, .overlay-lane");
    const scroll = row?.closest(".timeline-scroll");
    if (!scroll) return measured.rect;
    // These rows sit above the marker lane, which a bar right under them would cover.
    const { left, top, right, bottom } = measured.rect;
    const under = Math.max(bottom, timelineChromeBottom(scroll));
    return { left, top, right, bottom: under };
  }, []);

  const placeClearOfFind = useCallback<PanelPlacer>(
    (input) => {
      const clearAvail = () => {
        if (availRef.current !== null) {
          availRef.current = null;
          setAvail(null);
        }
      };
      const el = ref.current;
      const findEl = findExcludeRef.current;
      if (!el?.isConnected || !findEl?.isConnected) {
        clearAvail();
        return null;
      }
      const findRect = findEl.getBoundingClientRect();
      if (findRect.right <= findRect.left || findRect.bottom <= findRect.top) {
        clearAvail();
        return null;
      }
      const anchorRect = rect() ?? el.getBoundingClientRect();
      const withinEl = withinRef.current ?? root;
      const withinRect = withinEl
        ? withinEl.getBoundingClientRect()
        : {
            left: input.viewport.left,
            top: input.viewport.top,
            right: input.viewport.left + input.viewport.width,
            bottom: input.viewport.top + input.viewport.height,
          };
      const naturalWidth = Math.max(
        Number(input.element.dataset.naturalWidth) || 0,
        input.panel.width,
      );
      const { placed, avail: nextAvail } = placeClearOfExclusion({
        anchor: anchorRect,
        panel: input.panel,
        naturalWidth,
        viewport: input.viewport,
        excluded: areaRects(exclusion.elements()),
        avoidBox: findRect,
        within: withinRect,
        margin: input.margin,
        gap: input.gap,
        clearTop: clearTop(),
      });
      if (nextAvail !== availRef.current) {
        availRef.current = nextAvail;
        setAvail(nextAvail);
      }
      return placed;
    },
    [clearTop, exclusion, rect, root],
  );

  useLayoutEffect(() => {
    if (!scriptAnchored && findExcluded === null && availRef.current !== null) {
      availRef.current = null;
      setAvail(null);
    }
  }, [scriptAnchored, findExcluded]);

  const present = enabled && node !== null && node.isConnected && !state.lost;
  const pinned = state.pinned;
  return {
    ref,
    clearTop,
    clearStart,
    placer: scriptAnchored
      ? placeInScript
      : findExcluded !== null
        ? placeClearOfFind
        : null,
    avail: scriptAnchored || findExcluded !== null ? avail : undefined,
    exclusion,
    moves,
    rect,
    present,
    pinned,
    resolvingRange: enabled && rangeSelected && !located.forRange,
    visible: present && !pinned,
  };
}
