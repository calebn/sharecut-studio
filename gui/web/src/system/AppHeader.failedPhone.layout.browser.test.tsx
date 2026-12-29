import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { AppHeader } from "./AppHeader";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.removeAttribute("data-shell");
  document.documentElement.removeAttribute("data-frame-short");
  document.documentElement.style.fontSize = "";
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

const TITLE = "Sweep the long way round · part two of the long episode";

type Save =
  | { state: "failed"; failure?: "project-unavailable" }
  | { state: "saved" }
  | { state: "saving" }
  | { state: "waiting"; waiting: number };

async function render(
  width: number,
  rootPx: number,
  {
    save = { state: "failed" },
    short = false,
    canRedo = true,
    redoReason,
  }: {
    save?: Save;
    short?: boolean;
    canRedo?: boolean;
    redoReason?: string;
  } = {},
) {
  await page.viewport(Math.max(width, 320), 800);
  document.documentElement.setAttribute("data-shell", "phone");
  document.documentElement.style.fontSize = `${rootPx}px`;
  host = document.createElement("div");
  host.style.cssText = `inline-size:${width}px;`;
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(
    createElement(AppHeader, {
      title: TITLE,
      save,
      compact: short,
      canRedo,
      ...(redoReason ? { redoReason } : {}),
      onInvite: () => {},
      onPalette: () => {},
    }),
  );
  await document.fonts.ready;
  await frame();
  await frame();
  const width_ = (selector: string) =>
    host?.querySelector<HTMLElement>(selector)?.getBoundingClientRect().width ??
    0;
  const top_ = (selector: string) =>
    host?.querySelector<HTMLElement>(selector)?.getBoundingClientRect().top ??
    Number.NaN;
  const bottom_ = (selector: string) =>
    host?.querySelector<HTMLElement>(selector)?.getBoundingClientRect()
      .bottom ?? Number.NaN;
  const header = host.querySelector<HTMLElement>(".sys-app-header-host");
  return {
    words: width_(".sys-save-text"),
    title: width_(".sys-header-title"),
    history: width_(".sys-header-history"),
    redo: width_(".sys-header-history > :last-child"),
    light: width_(".sys-save-btn"),
    symbol: width_(".sys-header-symbol"),
    lightTop: top_(".sys-save-btn"),
    menuTop: top_(".sys-header-menu"),
    menuBottom: bottom_(".sys-header-menu"),
    isShort: host.querySelector(".sys-header-short") !== null,
    scrolls: header ? header.scrollWidth > header.clientWidth : true,
  };
}

const UNDO_BACK_REM = 22.25;
const WORDS_REM = 26;

describe("a failed save in the phone header", () => {
  for (const width of [321, 340, 356, 360, 375, 390, 412, 414]) {
    it(`shows the words and keeps the Project name at ${width}px`, async () => {
      const box = await render(width, 16);
      expect(box.isShort).toBe(false);
      expect(box.words).toBeGreaterThan(20);
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.light).toBeGreaterThanOrEqual(44);
      expect(box.scrolls).toBe(false);
      expect(box.redo, "Redo steps aside").toBe(0);
      if (width / 16 < UNDO_BACK_REM) expect(box.history).toBe(0);
      else expect(box.history, "Undo stays").toBeGreaterThan(0);
    });
  }

  for (const width of [416, 430]) {
    it(`draws the words with Undo and Redo at ${width}px`, async () => {
      const box = await render(width, 16);
      expect(box.words).toBeGreaterThan(20);
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.history).toBeGreaterThanOrEqual(88);
      expect(box.redo).toBeGreaterThan(0);
      expect(box.scrolls).toBe(false);
    });
  }

  for (const width of [321, 356, 360, 390, 414]) {
    it(`keeps the Project name at ${width}px when the project cannot be saved`, async () => {
      const box = await render(width, 16, {
        save: { state: "failed", failure: "project-unavailable" },
      });
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.light).toBeGreaterThanOrEqual(44);
      expect(box.scrolls).toBe(false);
    });
  }

  it("keeps the glyph button without the words at 320px", async () => {
    const box = await render(320, 16);
    expect(box.words).toBeLessThan(5);
    expect(box.light).toBeGreaterThanOrEqual(44);
    expect(box.scrolls).toBe(false);
  });

  it("keeps the glyph button at twice the text size on a 360px phone", async () => {
    const box = await render(360, 32);
    expect(box.words).toBeLessThan(5);
    expect(box.light).toBeGreaterThanOrEqual(44);
    expect(box.scrolls).toBe(false);
  });

  it("draws the words at twice the text size once the header is wider than 20rem", async () => {
    const box = await render(700, 32);
    expect(700 / 32).toBeGreaterThan(20);
    expect(700 / 32).toBeLessThan(UNDO_BACK_REM);
    expect(box.words).toBeGreaterThan(20);
    expect(box.title).toBeGreaterThanOrEqual(120);
    expect(box.history).toBe(0);
    expect(box.scrolls).toBe(false);
  });

  for (const width of [360, 390]) {
    it(`keeps the history in a short frame at ${width}px, with the glyph button only`, async () => {
      const box = await render(width, 16, { short: true });
      expect(box.isShort).toBe(true);
      expect(box.words).toBeLessThan(5);
      expect(box.history).toBeGreaterThanOrEqual(88);
      expect(box.light).toBeGreaterThanOrEqual(44);
      expect(box.scrolls).toBe(false);
    });
  }

  it("still draws the words in a short frame from 26rem", async () => {
    const box = await render(WORDS_REM * 16, 16, { short: true });
    expect(box.isShort).toBe(true);
    expect(box.words).toBeGreaterThan(20);
    expect(box.history).toBeGreaterThanOrEqual(88);
  });

  for (const width of [360, 390]) {
    for (const state of ["saved", "saving"] as const) {
      it(`keeps Undo and Redo while the light is ${state} at ${width}px`, async () => {
        const box = await render(width, 16, { save: { state } });
        expect(box.history).toBeGreaterThanOrEqual(88);
        expect(box.redo).toBeGreaterThan(0);
        expect(box.words).toBeLessThan(5);
        expect(box.scrolls).toBe(false);
      });
    }
  }

  for (const state of ["failed", "saved"] as const) {
    it(`keeps the light on the Project button's row at 320px and 48px text while ${state}`, async () => {
      const box = await render(320, 48, { save: { state } });
      expect(box.lightTop).toBeGreaterThanOrEqual(box.menuTop - 1);
      expect(box.lightTop).toBeLessThan(box.menuBottom);
    });
  }

  for (const [width, rootPx, save] of [
    [320, 20, { state: "saved" }],
    [360, 20, { state: "saved" }],
    [320, 24, { state: "saved" }],
    [320, 48, { state: "saved" }],
    [320, 48, { state: "failed" }],
    [320, 48, { state: "waiting", waiting: 3 }],
  ] as const) {
    it(`keeps the Project name at 120px beside the light at ${width}px and ${rootPx}px text while ${save.state}`, async () => {
      const box = await render(width, rootPx, { save });
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.lightTop).toBeLessThan(box.menuBottom);
    });
  }

  it("keeps the brand symbol as the Project button's face in a short frame at 48px text", async () => {
    document.documentElement.setAttribute("data-frame-short", "");
    const box = await render(320, 48, { save: { state: "saved" } });
    expect(box.symbol).toBeGreaterThan(0);
  });

  for (const width of [360, 390, 412, 414]) {
    it(`hides Redo and its unavailable sr-only note on failed save at ${width}px`, async () => {
      const box = await render(width, 16, {
        canRedo: false,
        redoReason: "Nothing to redo.",
      });
      expect(box.redo, "Redo steps aside even with sr-only note").toBe(0);
      expect(box.history, "Undo stays").toBeGreaterThan(0);
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.scrolls).toBe(false);
    });
  }

  for (const [width, save] of [
    [430, { state: "saved" }],
    [570, { state: "saved" }],
    [430, { state: "waiting", waiting: 3 }],
    [570, { state: "failed" }],
    [577, { state: "failed" }],
    [640, { state: "failed" }],
  ] as const) {
    it(`keeps the Project name at 120px at ${width}px while ${save.state}`, async () => {
      const box = await render(width, 16, { save });
      expect(box.title).toBeGreaterThanOrEqual(120);
      expect(box.scrolls).toBe(false);
    });
  }
});
