import { expect, type Page } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { openProject } from "./stageNav";
import { openScript, selectWord as pressWord } from "./transcriptEdit";

export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface ScriptBarProbe {
  viewport: { width: number; height: number };
  bar: Box | null;
  barButtons: { name: string; width: number; height: number }[];
  header: Box;
  headerButtons: { name: string; box: Box; covered: boolean }[];
  region: Box;
  selected: Box | null;
  lineAbove: { key: string; covered: boolean }[];
  coveredWords: string[];
  headerOverlap: number;
  trackHeaders: Box | null;
}

export const SCRIPT_BAR = '[role="toolbar"][aria-label="Selection actions"]';

export function probeScriptBar(page: Page): Promise<ScriptBarProbe> {
  return page.evaluate((barSelector) => {
    const box = (el: Element): Box => {
      const r = el.getBoundingClientRect();
      return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
    };
    const bar = document.querySelector<HTMLElement>(barSelector);
    const trackHeaders = document.querySelector<HTMLElement>(".track-headers");
    const header = document.querySelector<HTMLElement>(".sys-script-header");
    const words = [
      ...document.querySelectorAll<HTMLElement>(".sys-script-word"),
    ];
    const selected = words.filter((w) => w.hasAttribute("data-selected"));
    let scroller: HTMLElement | null = (selected[0] ?? words[0] ?? null)
      ?.parentElement as HTMLElement | null;
    while (
      scroller &&
      !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)
    )
      scroller = scroller.parentElement;
    if (!bar || !header || !scroller) throw new Error("Script bar not drawn");
    const scrollBox = box(scroller);
    const headerBox = box(header);
    const region: Box = {
      left: scrollBox.left,
      top: Math.max(scrollBox.top, headerBox.bottom),
      right: scrollBox.right,
      bottom: Math.min(scrollBox.bottom, window.innerHeight),
    };
    const barBox = box(bar);
    const overlap = (a: Box, b: Box) =>
      Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) *
      Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
    const hitsBar = (x: number, y: number) => {
      const hit = document.elementFromPoint(x, y);
      return hit !== null && bar.contains(hit);
    };
    const centre = (r: Box) => {
      const left = Math.max(r.left, region.left);
      const right = Math.min(r.right, region.right);
      const top = Math.max(r.top, region.top);
      const bottom = Math.min(r.bottom, region.bottom);
      return right > left && bottom > top
        ? { x: (left + right) / 2, y: (top + bottom) / 2 }
        : null;
    };
    const selBox: Box | null = selected.length
      ? {
          left: Math.min(...selected.map((w) => box(w).left)),
          top: Math.min(...selected.map((w) => box(w).top)),
          right: Math.max(...selected.map((w) => box(w).right)),
          bottom: Math.max(...selected.map((w) => box(w).bottom)),
        }
      : null;
    const first = selected[0] ? box(selected[0]) : null;
    const lineHeight = first ? first.bottom - first.top : 0;
    const visible = words.flatMap((w) => {
      const point = centre(box(w));
      return point ? [{ key: w.dataset.wordKey ?? "", point }] : [];
    });
    const lineAbove = first
      ? words.flatMap((w) => {
          const r = box(w);
          const point = centre(r);
          const above =
            r.bottom <= first.top + 1 &&
            r.bottom > first.top - lineHeight * 1.5;
          return point && above
            ? [
                {
                  key: w.dataset.wordKey ?? "",
                  covered: hitsBar(point.x, point.y),
                },
              ]
            : [];
        })
      : [];
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      bar: barBox,
      barButtons: [...bar.querySelectorAll<HTMLElement>("button")].map((b) => ({
        name: b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
        width: b.getBoundingClientRect().width,
        height: b.getBoundingClientRect().height,
      })),
      header: headerBox,
      headerButtons: [...header.querySelectorAll<HTMLElement>("button")].map(
        (b) => {
          const r = box(b);
          return {
            name: b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
            box: r,
            covered: overlap(r, barBox) > 0,
          };
        },
      ),
      region,
      selected: selBox,
      lineAbove,
      coveredWords: visible
        .filter((v) => hitsBar(v.point.x, v.point.y))
        .map((v) => v.key),
      headerOverlap: overlap(barBox, headerBox),
      trackHeaders: trackHeaders ? box(trackHeaders) : null,
    };
  }, SCRIPT_BAR);
}

export async function settledProbe(page: Page): Promise<ScriptBarProbe> {
  let last = "";
  let stable = 0;
  let latest: ScriptBarProbe | null = null;
  await expect
    .poll(async () => {
      await page.evaluate(
        () =>
          new Promise<void>((done) =>
            requestAnimationFrame(() => requestAnimationFrame(() => done())),
          ),
      );
      latest = await probeScriptBar(page);
      const text = JSON.stringify(latest.bar);
      stable = text === last ? stable + 1 : 0;
      last = text;
      return stable >= 2;
    })
    .toBe(true);
  if (!latest) throw new Error("no probe");
  return latest;
}

export async function openScriptWithBar(
  page: Page,
  projectPath: string = e2eProjectPath,
): Promise<void> {
  await openProject(page, projectPath);
  await openScript(page);
}

export async function wordKeyOnLine(page: Page, line: number): Promise<string> {
  return page.evaluate((wanted) => {
    const words = [
      ...document.querySelectorAll<HTMLElement>(
        '.sys-script-word[data-word-key^="reference:"]',
      ),
    ].slice(0, 21);
    const tops = [...new Set(words.map((w) => w.getBoundingClientRect().top))];
    const top = tops.at(wanted) ?? tops[0];
    const hit = words.find((w) => w.getBoundingClientRect().top === top);
    if (!hit?.dataset.wordKey) throw new Error("no word on that line");
    return hit.dataset.wordKey;
  }, line);
}

export async function scriptScrollTo(
  page: Page,
  where: "bottom" | number,
): Promise<void> {
  await page.evaluate((to) => {
    let el: HTMLElement | null = document.querySelector<HTMLElement>(
      ".sys-script-word",
    )?.parentElement as HTMLElement | null;
    while (el && !/(auto|scroll)/.test(getComputedStyle(el).overflowY))
      el = el.parentElement;
    if (el) el.scrollTop = to === "bottom" ? el.scrollHeight : to;
  }, where);
}

export async function selectWord(
  page: Page,
  key: string,
  touch: boolean,
): Promise<void> {
  const word = page.locator(`.sys-script-word[data-word-key="${key}"]`);
  if (touch) await pressWord(page, word);
  else await word.dblclick({ timeout: 5000 });
  await expect(word).toHaveAttribute("data-selected");
}

export async function extendBy(page: Page, words: number): Promise<void> {
  for (let n = 0; n < words; n++) await page.keyboard.press("Shift+ArrowRight");
}

export async function pointerOnBar(
  page: Page,
  point: { x: number; y: number },
): Promise<boolean> {
  return page.evaluate(
    ([x, y, selector]) => {
      const bar = document.querySelector(selector as string);
      const hit = document.elementFromPoint(x as number, y as number);
      return bar !== null && hit !== null && bar.contains(hit);
    },
    [point.x, point.y, SCRIPT_BAR],
  );
}

export async function endKnobCentre(
  page: Page,
): Promise<{ x: number; y: number }> {
  const knob = page.locator('.sys-handle[data-edge="end"] .sys-handle-knob');
  const box = await knob.boundingBox();
  if (!box) throw new Error("End knob not drawn");
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}
