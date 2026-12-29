import type { ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

let host: HTMLElement | undefined;
let root: Root | undefined;

export function unmountFromBrowser(): void {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
}

/** Renders a component into a host of a set size, with fonts in and its boxes at rest. Set the viewport first. */
export async function mountInBrowser(
  node: ReactNode,
  style = "",
): Promise<HTMLElement> {
  unmountFromBrowser();
  host = document.createElement("div");
  host.style.cssText = style;
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(node);
  await settled(host);
  return host;
}

/**
 * A web face loads on first use and moves the words after `fonts.ready` has
 * resolved: wait until every box holds still for several frames.
 */
async function settled(el: HTMLElement): Promise<void> {
  const boxes = () =>
    [...el.querySelectorAll("*")]
      .map((child) => {
        const { x, y, width, height } = child.getBoundingClientRect();
        return `${x},${y},${width},${height}`;
      })
      .join(";");
  let last = "";
  let same = 0;
  for (let frame = 0; frame < 120 && same < 6; frame += 1) {
    await twoFrames();
    await document.fonts.ready;
    const next = boxes();
    same = next === last ? same + 1 : 0;
    last = next;
  }
}

export const twoFrames = () =>
  new Promise<void>((resolve) =>
    requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
  );

export function must<T extends Element = HTMLElement>(
  within: ParentNode,
  selector: string,
): T {
  const el = within.querySelector<T>(selector);
  if (!el) throw new Error(`Nothing matches ${selector}`);
  return el;
}
