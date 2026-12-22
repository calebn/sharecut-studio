/**
 * Keyboard tooltips (#6510 ONB-06). A native `title` shows only under a mouse, so a keyboard user never sees a
 * control's tooltip or the shortcut it names ("Undo Cut (Ctrl+Z)"). One document listener shows the focused
 * control's `title` in a small bubble while focus is visible, the way the pointer tooltip would read.
 *
 * The bubble is `aria-hidden`: the title already reaches assistive tech as the control's name or description, so
 * reading it again would say it twice. It ignores pointer and touch focus (no `:focus-visible`), text fields (the
 * bubble would cover what is typed), and empty titles. Escape hides it without moving focus (WCAG 1.4.13); it also
 * hides on blur, scroll, resize and any press, and follows a title that changes while focused.
 */

export const FOCUS_TOOLTIP_CLASS = "ui-focus-tooltip";

/** Gap between the control and the bubble, in CSS px. */
const GAP = 6;
/** Keep the bubble this far inside the viewport edge, in CSS px. */
const EDGE = 8;

const TEXT_ENTRY =
  "input:not([type=button],[type=submit],[type=reset],[type=checkbox],[type=radio],[type=range],[type=color],[type=file]), textarea, select, [contenteditable]:not([contenteditable=false])";

function focusVisible(element: Element): boolean {
  try {
    return element.matches(":focus-visible");
  } catch {
    // Engines without :focus-visible support (older test DOMs) count every focus as keyboard focus.
    return true;
  }
}

function tipOf(element: Element): string | null {
  if (element.matches(TEXT_ENTRY)) return null;
  const title = element.getAttribute("title")?.trim();
  return title ? title : null;
}

/** Below the control, flipped above when it would run off the bottom, kept inside the viewport sideways. */
export function placeTip(
  anchor: Pick<DOMRect, "left" | "right" | "top" | "bottom">,
  bubble: { width: number; height: number },
  viewport: { width: number; height: number },
): { left: number; top: number } {
  const centre = (anchor.left + anchor.right) / 2;
  const left = Math.min(
    Math.max(centre - bubble.width / 2, EDGE),
    Math.max(EDGE, viewport.width - EDGE - bubble.width),
  );
  const below = anchor.bottom + GAP;
  const top =
    below + bubble.height > viewport.height - EDGE &&
    anchor.top - GAP - bubble.height >= EDGE
      ? anchor.top - GAP - bubble.height
      : below;
  return { left, top };
}

/** Starts keyboard tooltips for `doc` and returns a stop function. Safe to call more than once per document. */
export function installFocusTooltips(doc: Document = document): () => void {
  const view = doc.defaultView;
  if (!view) return () => undefined;
  let bubble: HTMLDivElement | null = null;
  let anchor: Element | null = null;
  let watch: MutationObserver | null = null;

  const hide = () => {
    watch?.disconnect();
    watch = null;
    anchor = null;
    bubble?.remove();
    bubble = null;
  };

  const place = () => {
    if (!bubble || !anchor) return;
    const rect = anchor.getBoundingClientRect();
    const { left, top } = placeTip(
      rect,
      { width: bubble.offsetWidth, height: bubble.offsetHeight },
      { width: view.innerWidth, height: view.innerHeight },
    );
    bubble.style.left = `${left}px`;
    bubble.style.top = `${top}px`;
  };

  const show = (target: Element, text: string) => {
    hide();
    anchor = target;
    bubble = doc.createElement("div");
    bubble.className = FOCUS_TOOLTIP_CLASS;
    bubble.setAttribute("aria-hidden", "true");
    bubble.textContent = text;
    doc.body.append(bubble);
    place();
    watch = new view.MutationObserver(() => {
      if (!anchor || !bubble) return;
      const next = tipOf(anchor);
      if (next === null) hide();
      else {
        bubble.textContent = next;
        place();
      }
    });
    watch.observe(target, { attributes: true, attributeFilter: ["title"] });
  };

  const onFocusIn = (event: FocusEvent) => {
    const target = event.target;
    if (!(target instanceof view.Element)) return hide();
    const text = tipOf(target);
    if (text === null || !focusVisible(target)) return hide();
    show(target, text);
  };
  const onFocusOut = (event: FocusEvent) => {
    if (event.target === anchor) hide();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape") hide();
  };

  doc.addEventListener("focusin", onFocusIn);
  doc.addEventListener("focusout", onFocusOut);
  doc.addEventListener("keydown", onKeyDown, true);
  doc.addEventListener("pointerdown", hide, true);
  view.addEventListener("scroll", hide, true);
  view.addEventListener("resize", hide);
  return () => {
    hide();
    doc.removeEventListener("focusin", onFocusIn);
    doc.removeEventListener("focusout", onFocusOut);
    doc.removeEventListener("keydown", onKeyDown, true);
    doc.removeEventListener("pointerdown", hide, true);
    view.removeEventListener("scroll", hide, true);
    view.removeEventListener("resize", hide);
  };
}
