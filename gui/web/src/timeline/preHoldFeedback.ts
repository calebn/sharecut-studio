import type { HitPoint } from "./hitCandidates";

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
