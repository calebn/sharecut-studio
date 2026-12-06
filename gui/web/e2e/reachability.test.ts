import type { Page } from "@playwright/test";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type Reach, reachFailures } from "./reachability";

const page = {
  evaluate: async (callback: (arg: unknown) => Reach[], arg: unknown) =>
    callback(arg),
} as unknown as Page;

function geometry(
  element: HTMLElement,
  width = 24,
  height = 24,
  left = 10,
  top = 10,
) {
  Object.defineProperties(element, {
    offsetWidth: { configurable: true, value: width },
    offsetHeight: { configurable: true, value: height },
    scrollIntoView: { configurable: true, value: vi.fn() },
  });
  vi.spyOn(element, "getBoundingClientRect").mockReturnValue(
    new DOMRect(left, top, width, height),
  );
}

describe("reachFailures size exemptions", () => {
  let pin: HTMLButtonElement;
  const elementFromPoint = vi.fn<() => Element | null>();

  beforeEach(() => {
    document.body.innerHTML =
      '<section class="canvas"><button class="sys-marker-hit">Comment</button></section>';
    pin = document.querySelector<HTMLButtonElement>(".sys-marker-hit")!;
    geometry(pin);
    elementFromPoint.mockReturnValue(pin);
    Object.defineProperty(document, "elementFromPoint", {
      configurable: true,
      value: elementFromPoint,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    Reflect.deleteProperty(document, "elementFromPoint");
    document.body.innerHTML = "";
  });

  it("reports a 24 px ordinary control below the floor", async () => {
    pin.className = "ordinary";
    expect(
      await reachFailures(page, { sizeExempt: [".sys-marker-hit"] }),
    ).toMatchObject([{ failure: "small", layout: { width: 24, height: 24 } }]);
  });

  it("waives only the matching pin's size", async () => {
    expect(await reachFailures(page)).toMatchObject([{ failure: "small" }]);
    expect(
      await reachFailures(page, { sizeExempt: [".sys-marker-hit"] }),
    ).toEqual([]);
  });

  it("still reports a covered pin", async () => {
    const cover = document.createElement("div");
    document.body.append(cover);
    elementFromPoint.mockReturnValue(cover);
    expect(
      await reachFailures(page, { sizeExempt: [".sys-marker-hit"] }),
    ).toMatchObject([{ failure: "covered" }]);
  });

  it("still reports a pin outside the viewport", async () => {
    geometry(pin, 24, 24, -10);
    expect(
      await reachFailures(page, { sizeExempt: [".sys-marker-hit"] }),
    ).toMatchObject([{ failure: "outside-viewport" }]);
  });

  it("still reports a pin outside its container", async () => {
    geometry(document.querySelector<HTMLElement>(".canvas")!, 20, 100, 0, 0);
    expect(
      await reachFailures(page, {
        scope: ".canvas",
        sizeExempt: [".sys-marker-hit"],
      }),
    ).toMatchObject([{ failure: "overflows-container" }]);
  });

  it("keeps the floor for an ordinary child of an exempt target", async () => {
    const child = document.createElement("a");
    child.href = "#edit";
    child.textContent = "Edit";
    pin.append(child);
    geometry(child);
    expect(
      await reachFailures(page, { sizeExempt: [".sys-marker-hit"] }),
    ).toMatchObject([{ failure: "small", control: 'a "Edit"' }]);
  });

  it("retains existing dense filtering for descendants and geometry", async () => {
    geometry(pin, 24, 24, -10);
    expect(await reachFailures(page, { dense: [".canvas"] })).toEqual([]);
  });
});

describe("reachFailures visually-hidden sr-only controls", () => {
  const elementFromPoint = vi.fn<() => Element | null>();

  beforeEach(() => {
    Object.defineProperty(document, "elementFromPoint", {
      configurable: true,
      value: elementFromPoint,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    Reflect.deleteProperty(document, "elementFromPoint");
    document.body.innerHTML = "";
  });

  it("excludes an unfocused sr-only skip link clipped with inset(50%)", async () => {
    document.body.innerHTML =
      '<a href="#stage-player" class="stage-skip-link">Skip to player</a>';
    const link = document.querySelector<HTMLAnchorElement>(".stage-skip-link")!;
    link.style.position = "fixed";
    link.style.width = "1px";
    link.style.height = "1px";
    link.style.overflow = "hidden";
    link.style.clipPath = "inset(50%)";
    geometry(link, 1, 1, 0, 0);
    elementFromPoint.mockReturnValue(link);

    expect(await reachFailures(page)).toEqual([]);
  });

  it("excludes controls with or inside an ancestor using legacy clip: rect(0, 0, 0, 0)", async () => {
    document.body.innerHTML = `
      <button class="sr-only-btn">Hidden action</button>
      <span class="sr-only-wrap"><a href="#help" class="wrapped">Help</a></span>
    `;
    const btn = document.querySelector<HTMLButtonElement>(".sr-only-btn")!;
    btn.style.overflow = "hidden";
    btn.style.clip = "rect(0px, 0px, 0px, 0px)";
    geometry(btn, 1, 1, 0, 0);

    const wrap = document.querySelector<HTMLSpanElement>(".sr-only-wrap")!;
    wrap.style.overflow = "hidden";
    wrap.style.clip = "rect(0px, 0px, 0px, 0px)";
    geometry(wrap, 1, 1, 0, 0);

    const wrapped = document.querySelector<HTMLAnchorElement>(".wrapped")!;
    geometry(wrapped, 1, 1, 0, 0);

    expect(await reachFailures(page)).toEqual([]);
  });

  it("checks a revealed skip link against the touch floor", async () => {
    document.body.innerHTML =
      '<a href="#stage-player" class="stage-skip-link">Skip to player</a>';
    const link = document.querySelector<HTMLAnchorElement>(".stage-skip-link")!;
    link.style.overflow = "visible";
    link.style.clipPath = "none";
    elementFromPoint.mockReturnValue(link);

    geometry(link, 140, 48, 12, 12);
    expect(await reachFailures(page)).toEqual([]);

    geometry(link, 120, 32, 12, 12);
    expect(await reachFailures(page)).toMatchObject([
      {
        failure: "small",
        control: 'a.stage-skip-link "Skip to player"',
        layout: { width: 120, height: 32 },
      },
    ]);
  });

  it("still reports an ordinary visible 1x1 button without zero-area clipping", async () => {
    document.body.innerHTML = '<button class="tiny">Tiny</button>';
    const btn = document.querySelector<HTMLButtonElement>(".tiny")!;
    btn.style.overflow = "hidden";
    geometry(btn, 1, 1, 10, 10);
    elementFromPoint.mockReturnValue(btn);

    expect(await reachFailures(page)).toMatchObject([
      {
        failure: "small",
        control: 'button.tiny "Tiny"',
        layout: { width: 1, height: 1 },
      },
    ]);
  });
});
