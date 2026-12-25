/**
 * Tooltips are `data-tip` attributes, never `title`, so the browser draws no box of its own. `tooltip.ts` shows the
 * one bubble for them on hover and on keyboard focus.
 */
import { describedBy } from "./tipStore";

export type TipText = {
  text: string;
  detail?: string;
  /** Where the bubble goes: below the control unless this says above it or beside its `TIP_BOX`. */
  side?: "above" | "beside";
};

/** A string is drawn and is the control's description; `drawnOnly` is for what its name or visible text already says. */
export type TipSpec =
  | string
  | (Omit<TipText, "text"> & {
      text: string | null | undefined;
      drawnOnly: true;
    });

export type TipAttrs = {
  "data-tip"?: string;
  "data-tip-detail"?: string;
  "data-tip-side"?: "above" | "beside";
  "aria-describedby"?: string;
};

export type Described = { "aria-describedby"?: string | undefined };

/**
 * `own` is the control's own description id, which wins over the tip's text. Pass a conditional one here rather than
 * writing it beside the spread: an `undefined` written after the spread erases the tip's id.
 */
export function tip(
  spec: TipSpec | null | undefined,
  own?: Described,
): TipAttrs {
  const id = own?.["aria-describedby"];
  const kept = id ? { "aria-describedby": id } : undefined;
  const { text, detail, side } =
    typeof spec === "string" ? { text: spec } : (spec ?? { text: "" });
  if (!text?.trim()) return { ...kept };
  return {
    "data-tip": text,
    ...(detail?.trim() ? { "data-tip-detail": detail } : {}),
    ...(side ? { "data-tip-side": side } : {}),
    ...(kept ?? (typeof spec === "string" ? describedBy(text) : {})),
  };
}

/** For text the element shows only some of the time: `drawnOnly` while `shown` equals it, else also its description. */
export function tipUnless(
  text: string | null | undefined,
  shown: string | null | undefined,
  own?: Described,
): TipAttrs {
  return tip(text === shown ? { text, drawnOnly: true } : text, own);
}

/** Hovering here counts as hovering the tipped control inside. */
export const TIP_AREA = { "data-tip-area": "" } as const;
/** A bubble for a control in here is placed against this box, not the control. */
export const TIP_BOX = { "data-tip-box": "" } as const;

export function readTip(element: Element): TipText | null {
  const text = element.getAttribute("data-tip");
  if (!text?.trim()) return null;
  const detail = element.getAttribute("data-tip-detail");
  const side = element.getAttribute("data-tip-side");
  return {
    text,
    ...(detail ? { detail } : {}),
    ...(side === "above" || side === "beside" ? { side } : {}),
  };
}

/** The element whose tip a pointer on `from` is asking for: the nearest tip or area, as `title` inherits. */
export function tipOwner(from: Element): Element | null {
  const near = from.closest("[data-tip], [data-tip-area]");
  if (!near || near.hasAttribute("data-tip")) return near;
  return near.querySelector("[data-tip]");
}
