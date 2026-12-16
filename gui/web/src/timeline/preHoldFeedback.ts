import type { HitPoint } from "./hitCandidates";
import { HIT_KINDS, isHitKind } from "./inputContract";

export function takesQuickDrag(element: Element): boolean {
  const kind = element.getAttribute("data-hit-kind");
  return (
    element.getAttribute("data-hit-selected") === "true" &&
    isHitKind(kind) &&
    "quickDrag" in HIT_KINDS[kind]
  );
}

const PRE_HOLD_FEEDBACK_MS = 120;

export function beginPreHold(
  scope: Element,
  origin: HitPoint,
  emit: ((origin: HitPoint | null) => void) | undefined,
): (() => void) | null {
  if (!emit) return null;
  const doc = scope.ownerDocument;
  let end: (() => void) | null;
  const timer = setTimeout(() => {
    end = () => emit(null);
    emit(origin);
  }, PRE_HOLD_FEEDBACK_MS);
  end = () => clearTimeout(timer);
  const stop = () => {
    const finish = end;
    end = null;
    doc.removeEventListener("scroll", onScroll, true);
    finish?.();
  };
  const onScroll = (event: Event) => {
    const target = event.target;
    if (
      target === doc ||
      (target instanceof Element &&
        (target.contains(scope) || scope.contains(target)))
    ) {
      stop();
    }
  };
  doc.addEventListener("scroll", onScroll, { capture: true, passive: true });
  return stop;
}

export function bodyBehind(strip: Element, at: HitPoint): Element | null {
  if (!takesQuickDrag(strip)) return null;
  const box = strip.getBoundingClientRect();
  if (at.x >= box.left && at.x <= box.right) return null;
  return strip.closest(".clip-block")?.querySelector(".clip-hit") ?? null;
}
