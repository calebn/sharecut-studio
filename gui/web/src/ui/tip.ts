/**
 * Tooltips are `data-tip` attributes, never `title`, so the browser draws no box of its own. `tooltip.ts` shows the
 * one bubble for them on hover and on keyboard focus.
 */

export type TipText = {
  text: string;
  detail?: string;
  /** Where the bubble goes: below the control unless this says above it or beside its `TIP_BOX`. */
  side?: "above" | "beside";
};

/** A string is drawn and is the control's description; `drawnOnly` is for what its name or description already says. */
export type TipSpec = string | (TipText & { drawnOnly: true });

export type TipAttrs = {
  "data-tip"?: string;
  "data-tip-detail"?: string;
  "data-tip-side"?: "above" | "beside";
  "aria-description"?: string;
};

export function tip(spec: TipSpec | null | undefined): TipAttrs {
  const { text, detail, side } =
    typeof spec === "string" ? { text: spec } : (spec ?? { text: "" });
  if (!text.trim()) return {};
  return {
    "data-tip": text,
    ...(detail?.trim() ? { "data-tip-detail": detail } : {}),
    ...(side ? { "data-tip-side": side } : {}),
    ...(typeof spec === "string" ? { "aria-description": text } : {}),
  };
}

/** Hovering here counts as hovering the tipped control inside. */
export const TIP_AREA = { "data-tip-area": "" } as const;
/** A bubble for a control in here is placed against this box, not the control. */
export const TIP_BOX = { "data-tip-box": "" } as const;

/** The element's own tip. */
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
