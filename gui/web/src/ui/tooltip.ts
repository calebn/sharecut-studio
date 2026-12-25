/**
 * The one tooltip. Hovering a `data-tip` control shows it after a rest (mouse and pen, never touch); keyboard focus
 * shows it at once (#6510 ONB-06).
 *
 * The bubble is `aria-hidden` and takes no pointer events: the control already says it, and a click lands on what is
 * under it. Escape hides it without being consumed (WCAG 1.4.13), and the pointer can cross onto it without it
 * closing. It shows as a manual popover so it draws over open menus and anchored dialogs.
 */
import {
  type AnchorRect,
  besideReach,
  placeAnchored,
  visualViewportBox,
} from "./anchoredPlacement";
import { readTip, type TipText, tipOwner } from "./tip";
import { IDLE, type State, step, type TooltipEvent } from "./tooltipMachine";

export const TOOLTIP_CLASS = "ui-tip";

/** The bubble's widest, in rem (`tooltip.css`); a control larger than this gets its tip at the pointer. */
const MAX_REM = 20;

const TEXT_ENTRY =
  "[role=textbox], [role=combobox], [role=searchbox], input:not([type=button],[type=submit],[type=reset],[type=checkbox],[type=radio],[type=range],[type=color],[type=file]), textarea, select, [contenteditable]:not([contenteditable=false])";

const NAV_KEY = /^(Tab|Arrow(Up|Down|Left|Right)|Home|End|Page(Up|Down))$/;

const TIP_ATTRIBUTES = ["data-tip", "data-tip-detail", "data-tip-side"];

type Point = { x: number; y: number };

type Bubble = {
  element: HTMLDivElement;
  anchor: Element;
  by: "hover" | "focus";
  side: TipText["side"];
  at: Point | null;
  placedFor: string;
  watch: MutationObserver;
};

function focusVisible(element: Element): boolean {
  try {
    return element.matches(":focus-visible");
  } catch {
    // Engines without :focus-visible support (older test DOMs) count every focus as keyboard focus.
    return true;
  }
}

const within = (rect: AnchorRect, { x, y }: Point) =>
  rect.right > rect.left &&
  x >= rect.left &&
  x <= rect.right &&
  y >= rect.top &&
  y <= rect.bottom;

function reach(anchor: AnchorRect, bubble: DOMRect, side: string): AnchorRect {
  if (bubble.width === 0) return bubble;
  if (side.startsWith("inline")) return besideReach(anchor, bubble);
  return {
    left: Math.min(anchor.left, bubble.left),
    right: Math.max(anchor.right, bubble.right),
    top: side === "above" ? bubble.top : anchor.bottom,
    bottom: side === "above" ? anchor.top : bubble.bottom,
  };
}

/** `point` is on a straight way from `spot` to the near edge of a bubble above or below it. */
function headingTo(spot: Point, bubble: DOMRect, point: Point): boolean {
  const edge = bubble.top > spot.y ? bubble.top : bubble.bottom;
  const way = (point.y - spot.y) / (edge - spot.y);
  return (
    way > 0 &&
    way <= 1 &&
    point.x >= spot.x + way * (bubble.left - spot.x) &&
    point.x <= spot.x + way * (bubble.right - spot.x)
  );
}

function boxOf(anchor: Element): AnchorRect {
  const own = anchor.getBoundingClientRect();
  const box = anchor.closest("[data-tip-box]")?.getBoundingClientRect();
  return box
    ? { left: box.left, right: box.right, top: own.top, bottom: own.bottom }
    : own;
}

class Tooltips {
  private state: State = IDLE;
  private bubble: Bubble | null = null;
  private focusWatch: MutationObserver | null = null;
  private point: Point | null = null;
  private timer: number | undefined;
  private frame = 0;
  private readonly stopped = new AbortController();
  private readonly doc: Document;
  private readonly view: Window & typeof globalThis;

  constructor(doc: Document, view: Window & typeof globalThis) {
    this.doc = doc;
    this.view = view;
    const options = { capture: true, signal: this.stopped.signal };
    doc.addEventListener("pointermove", this.onMove, options);
    doc.addEventListener("pointerout", this.onOut, options);
    doc.addEventListener("pointerdown", this.onPress, options);
    // On the window, and installed before React renders, so it runs ahead of a popover's window listener that
    // stops Tab: focus handed back to the trigger must know a navigation key moved it.
    view.addEventListener("keydown", this.onKey, options);
    doc.addEventListener("focusin", this.onFocus, options);
    doc.addEventListener("focusout", this.onBlur, options);
  }

  stop() {
    this.stopped.abort();
    this.view.clearTimeout(this.timer);
    this.state = IDLE;
    this.focusWatch?.disconnect();
    this.remove();
  }

  send(event: TooltipEvent) {
    const next = step(this.state, event);
    if (next === this.state) return;
    this.state = next;
    this.view.clearTimeout(this.timer);
    if (next.at === "arming") {
      this.timer = this.view.setTimeout(
        this.due,
        Math.max(0, next.openAt - this.view.performance.now()),
      );
    }
    this.draw();
  }

  private readonly due = () => {
    const state = this.state;
    if (state.at !== "arming") return;
    const now = this.view.performance.now();
    if (this.movedAway(state.anchor)) {
      this.send({ type: "gone", anchor: state.anchor, now });
      return;
    }
    const drawn = state.anchor.isConnected ? readTip(state.anchor) : null;
    // A timer can fire a fraction early; the machine holds the line at `openAt`.
    this.send({ type: "due", drawn, now: Math.max(now, state.openAt) });
  };

  /** The tip a pointer at `point` over `target` is on: the open one holds its bubble and the gap to it. */
  private tipAt(target: Element, point: Point): Element | null {
    const open = this.bubble;
    const owner = tipOwner(target);
    if (!open || owner === open.anchor || !this.holds(open.anchor)) {
      return owner;
    }
    const anchor = this.placeRect(open);
    const drawn = open.element.getBoundingClientRect();
    const side = open.element.dataset.side ?? "";
    if (within(reach(anchor, drawn, side), point)) return open.anchor;
    // A tip beside its `TIP_BOX` is reached across the rest of the box.
    const box =
      open.side === "beside"
        ? open.anchor.closest("[data-tip-box]")?.getBoundingClientRect()
        : undefined;
    return owner ?? (box && within(box, point) ? open.anchor : null);
  }

  /** Where a control larger than the bubble has its hover tip pinned: the pointer's spot when it opened. */
  private pinnedAt({ anchor, at, side }: Bubble): Point | null {
    if (!at || side === "beside") return null;
    const { width, height } = anchor.getBoundingClientRect();
    const max = MAX_REM * this.rootPx();
    return width > max || height > max ? at : null;
  }

  /** The pointer left a pinned tip's spot and is neither on the bubble nor on the way to it. */
  private strayed(anchor: Element, point: Point): boolean {
    const open = this.bubble;
    const spot = open?.anchor === anchor ? this.pinnedAt(open) : null;
    if (!open || !spot) return false;
    if (Math.hypot(point.x - spot.x, point.y - spot.y) <= this.rootPx()) {
      return false;
    }
    const drawn = open.element.getBoundingClientRect();
    return !within(drawn, point) && !headingTo(spot, drawn, point);
  }

  private holds(anchor: Element): boolean {
    const { state } = this;
    const shown =
      state.at === "open" ? state : state.at === "arming" ? state.keep : null;
    return (
      shown?.anchor === anchor && (shown.by === "hover" || shown.under === true)
    );
  }

  /** The page moved under a still pointer and took `anchor` with it. */
  private movedAway(anchor: Element): boolean {
    if (!this.point) return false;
    const hit = this.doc.elementFromPoint(this.point.x, this.point.y);
    if (hit === null) return false;
    const at = this.tipAt(hit, this.point);
    const { state } = this;
    // A kept tip stays while the pointer is on the control that is arming.
    const arming =
      state.at === "arming" && state.keep?.anchor === anchor && at !== null
        ? state.anchor
        : anchor;
    return at !== anchor && at !== arming;
  }

  private readonly onMove = (event: PointerEvent) => {
    if (event.pointerType === "touch" || event.buttons !== 0) return;
    const { clientX: x, clientY: y, target } = event;
    // A scroll under a still pointer can report a move to the same place.
    if (this.point?.x === x && this.point.y === y) return;
    this.point = { x, y };
    if (!(target instanceof this.view.Element)) return;
    const anchor = this.tipAt(target, this.point);
    if (anchor && this.strayed(anchor, this.point)) {
      this.send({
        type: "strayed",
        anchor,
        now: this.view.performance.now(),
      });
      return;
    }
    const drawn = anchor && readTip(anchor);
    this.send({
      type: "move",
      tip: anchor && drawn ? { anchor, drawn } : null,
      now: this.view.performance.now(),
    });
  };

  private readonly onOut = (event: PointerEvent) => {
    if (event.pointerType === "touch" || event.relatedTarget !== null) return;
    this.point = null;
    this.send({
      type: "move",
      tip: null,
      now: this.view.performance.now(),
    });
  };

  private readonly onPress = (event: PointerEvent) => {
    this.point = { x: event.clientX, y: event.clientY };
    const { target } = event;
    const anchor =
      target instanceof this.view.Element ? tipOwner(target) : null;
    this.send({ type: "press", anchor, touch: event.pointerType === "touch" });
  };

  private readonly onKey = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      this.send({ type: "escape" });
      return;
    }
    const { target } = event;
    const typedIn =
      target instanceof this.view.Element && target.matches(TEXT_ENTRY)
        ? target
        : null;
    this.send({ type: "key", nav: NAV_KEY.test(event.key), typedIn });
  };

  private readonly onFocus = (event: FocusEvent) => {
    const { target } = event;
    if (!(target instanceof this.view.Element)) return;
    this.focusWatch?.disconnect();
    if (target.matches(TEXT_ENTRY) || !focusVisible(target)) return;
    this.watchFocused(target);
    const drawn = readTip(target);
    if (drawn) this.send({ type: "focus", anchor: target, drawn });
  };

  /** A focused control can gain its tip later, as a track name does when a status arrives. */
  private watchFocused(target: Element) {
    let had = readTip(target) !== null;
    this.focusWatch = new this.view.MutationObserver(() => {
      const drawn = readTip(target);
      if (drawn && !had && this.state.at === "idle") {
        this.send({ type: "focus", anchor: target, drawn });
      }
      had = drawn !== null;
    });
    this.focusWatch.observe(target, { attributeFilter: TIP_ATTRIBUTES });
  }

  private readonly onBlur = (event: FocusEvent) => {
    this.focusWatch?.disconnect();
    if (event.target instanceof this.view.Element) {
      this.send({ type: "blur", anchor: event.target });
    }
  };

  private draw() {
    const state = this.state;
    const wanted =
      state.at === "open" ? state : state.at === "arming" ? state.keep : null;
    if (!wanted) return this.remove();
    if (this.bubble?.anchor !== wanted.anchor) {
      this.remove();
      this.create(wanted.anchor, wanted.by);
    }
    const bubble = this.bubble!;
    bubble.by = wanted.by;
    if (wanted.by === "focus") bubble.at = null;
    const lines = [
      ["ui-tip-text", wanted.drawn.text],
      ["ui-tip-detail", wanted.drawn.detail],
    ] as const;
    bubble.element.replaceChildren(
      ...lines.flatMap(([className, text]) => {
        if (!text) return [];
        const line = this.doc.createElement("span");
        line.className = className;
        line.dir = "auto";
        line.textContent = text;
        return [line];
      }),
    );
    this.place(bubble, wanted.drawn);
  }

  private create(anchor: Element, by: Bubble["by"]) {
    const element = this.doc.createElement("div");
    element.className = TOOLTIP_CLASS;
    element.setAttribute("aria-hidden", "true");
    this.doc.body.append(element);
    // Shown last, so it is above any menu or dialog already in the top layer.
    if (typeof element.showPopover === "function") {
      element.setAttribute("popover", "manual");
      try {
        element.showPopover();
      } catch {
        // Not in the top layer: drop the attribute, which would hide it, so it draws at its z-index.
        element.removeAttribute("popover");
      }
    }
    const watch = new this.view.MutationObserver(() => this.check());
    watch.observe(anchor, { attributeFilter: TIP_ATTRIBUTES });
    // Some engines fire no focusout when a focused control is removed, so watch for it leaving the page.
    watch.observe(this.doc.body, { childList: true, subtree: true });
    this.bubble = {
      element,
      anchor,
      by,
      side: undefined,
      at: by === "hover" ? this.point : null,
      placedFor: "",
      watch,
    };
    this.frame = this.view.requestAnimationFrame(this.follow);
  }

  private remove() {
    if (!this.bubble) return;
    this.view.cancelAnimationFrame(this.frame);
    this.bubble.watch.disconnect();
    this.bubble.element.remove();
    this.bubble = null;
  }

  private check() {
    const bubble = this.bubble;
    if (!bubble) return;
    const { anchor, by } = bubble;
    if (
      !anchor.isConnected ||
      (by === "focus" && anchor !== this.doc.activeElement)
    ) {
      this.send({ type: "gone", anchor, now: this.view.performance.now() });
      return;
    }
    const drawn = readTip(anchor);
    const lines = [...bubble.element.children].map((line) => line.textContent);
    const same =
      drawn !== null && lines[0] === drawn.text && lines[1] === drawn.detail;
    if (!same) this.send({ type: "changed", anchor, drawn });
  }

  /** Once a frame while a bubble is up: playback, scroll, zoom and reorder move controls with no event. */
  private readonly follow = () => {
    const bubble = this.bubble;
    if (!bubble) return;
    this.frame = this.view.requestAnimationFrame(this.follow);
    if (bubble.by === "hover" && this.movedAway(bubble.anchor)) {
      const now = this.view.performance.now();
      this.send({ type: "gone", anchor: bubble.anchor, now });
      return;
    }
    const tip = readTip(bubble.anchor);
    if (tip && this.placedFor(bubble) !== bubble.placedFor) {
      this.place(bubble, tip);
    }
  };

  private placeRect(bubble: Bubble): AnchorRect {
    if (bubble.side === "beside") return boxOf(bubble.anchor);
    const at = this.pinnedAt(bubble);
    return at
      ? { left: at.x, right: at.x, top: at.y, bottom: at.y + this.rootPx() }
      : bubble.anchor.getBoundingClientRect();
  }

  private placedFor(bubble: Bubble): string {
    const { left, top, right, bottom } = this.placeRect(bubble);
    return `${left} ${top} ${right} ${bottom}`;
  }

  private rootPx(): number {
    const root = this.view.getComputedStyle(this.doc.documentElement);
    return Number.parseFloat(root.fontSize) || 16;
  }

  private place(bubble: Bubble, tip: TipText) {
    const { element, anchor } = bubble;
    bubble.side = tip.side;
    element.style.maxHeight = "";
    element.style.maxWidth = "";
    const gap = this.rootPx() / 2;
    const prefer = tip.side === "beside" ? "inline-end" : (tip.side ?? "below");
    const rtl =
      prefer === "inline-end" &&
      this.view.getComputedStyle(anchor).direction === "rtl";
    const measured = () => {
      const size = { width: element.offsetWidth, height: element.offsetHeight };
      const placed = placeAnchored(
        this.placeRect(bubble),
        size,
        visualViewportBox(),
        { margin: gap, gap, align: "center", prefer, rtl },
      );
      return { size, placed };
    };
    let { size, placed } = measured();
    if (size.height > placed.maxHeight || size.width > placed.maxWidth) {
      element.style.maxWidth = `${placed.maxWidth}px`;
      ({ size, placed } = measured());
      if (size.height > placed.maxHeight) {
        element.style.maxHeight = `${placed.maxHeight}px`;
      }
    }
    element.style.left = `${placed.left}px`;
    element.style.top = `${placed.top}px`;
    element.dataset.side = placed.side;
    bubble.placedFor = this.placedFor(bubble);
  }
}

const installed = new WeakMap<Document, Tooltips>();

/** Starts tooltips for `doc` and returns a stop function. A second call for the same document reuses the first. */
export function installTooltips(doc: Document = document): () => void {
  const view = doc.defaultView;
  if (!view) return () => undefined;
  if (!installed.has(doc)) installed.set(doc, new Tooltips(doc, view));
  return () => {
    installed.get(doc)?.stop();
    installed.delete(doc);
  };
}

/** Closes `anchor`'s tip from the keyboard: it stays closed until the pointer leaves or a navigation key returns. */
export function closeTip(anchor: Element): void {
  installed.get(anchor.ownerDocument)?.send({ type: "close", anchor });
}
