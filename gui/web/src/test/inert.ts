/** jsdom does not reflect `inert` as an attribute or block clicks on it. */
export function isInert(node: HTMLElement | null): boolean {
  for (let el = node; el; el = el.parentElement) if (el.inert) return true;
  return false;
}
