export function revealHomeAction(home: HTMLElement, target: HTMLElement): void {
  const doc = home.ownerDocument;
  const view = doc.defaultView;
  if (!view || doc.activeElement !== target || !home.contains(target)) return;

  const rect = target.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const style = view.getComputedStyle(target);
  const outline =
    style.outlineStyle === "none"
      ? 0
      : (Number.parseFloat(style.outlineWidth) || 0) +
        Math.max(0, Number.parseFloat(style.outlineOffset) || 0);
  const frameTop = view.visualViewport?.offsetTop ?? 0;
  const frameBottom =
    frameTop + (view.visualViewport?.height ?? view.innerHeight);
  const bar = home.querySelector(".sys-home-bar");
  const visibleBottom =
    bar && !bar.contains(target)
      ? Math.min(frameBottom, bar.getBoundingClientRect().top)
      : frameBottom;
  const top = frameTop + outline;
  const bottom = visibleBottom - outline;
  if (bottom <= top) return;
  const delta =
    rect.top < top
      ? rect.top - top
      : rect.bottom > bottom
        ? rect.bottom - bottom
        : 0;
  if (delta) view.scrollBy({ top: delta, behavior: "instant" });
}
