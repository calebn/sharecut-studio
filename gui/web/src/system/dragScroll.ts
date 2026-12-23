/** Less than this out of sight is a gap, not something to scroll to. */
const WORTH_SCROLLING_PX = 8;

function scrolls(box: Element): boolean {
  return /^(auto|scroll)$/.test(getComputedStyle(box).overflowY);
}

/** The nearest box around *el* with more to show for a finger that moves by *dy*. */
export function scrollerFor(el: Element, dy: number): Element | null {
  for (let box = el.parentElement; box; box = box.parentElement) {
    const below = box.scrollHeight - box.clientHeight - box.scrollTop;
    const room = dy < 0 ? below >= WORTH_SCROLLING_PX : box.scrollTop > 0;
    if (room && scrolls(box)) return box;
  }
  return null;
}

/** Scrolls back to the top edge of *el* where it is above what its boxes show. */
export function revealTop(el: Element): void {
  for (let box = el.parentElement; box; box = box.parentElement) {
    if (box.scrollTop <= 0 || !scrolls(box)) continue;
    const above =
      box.getBoundingClientRect().top - el.getBoundingClientRect().top;
    if (above > 0) box.scrollTop -= above;
  }
}
