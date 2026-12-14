import { expect, type Locator, type Page } from "@playwright/test";
import { closeTools, openToolsIfFolded, runPaletteCommand } from "./stageNav";

export type Box = { x: number; y: number; width: number; height: number };

export const TOUCH_TARGET = 44;

export const player = (page: Page) =>
  page.getByRole("group", { name: "Player" });

export async function box(target: Locator): Promise<Box> {
  const b = await target.boundingBox();
  if (!b) throw new Error("no box");
  return b;
}

export function overlaps(a: Box, b: Box): boolean {
  return (
    Math.min(a.x + a.width, b.x + b.width) > Math.max(a.x, b.x) &&
    Math.min(a.y + a.height, b.y + b.height) > Math.max(a.y, b.y)
  );
}

export async function soloFirstTrackFromKeyboard(page: Page) {
  await page.locator(".track-headers .sys-track-main").first().focus();
  await page.keyboard.press("Enter");
  // Where Enter also opened the Inspector over the timeline (a card, or the
  // whole screen on a short one), close it and keep the selection.
  const inspector = page.locator(
    ".sys-inspector--card, .sys-inspector-takeover",
  );
  if (await inspector.isVisible())
    await inspector.getByRole("button", { name: /^(Close|Done)$/ }).click();
  await page.keyboard.press("Shift+S");
}

export async function soloFirstTrack(page: Page) {
  const headers = page.locator(".track-headers");
  const direct = headers.getByRole("button", { name: /^Solo / }).first();
  const firstRow = headers.locator(".sys-track").first();
  if (await firstRow.isVisible()) await firstRow.hover();
  if (await direct.isVisible()) {
    await direct.click();
    return;
  }
  const mix = page.getByRole("button", { name: "Mix", exact: true });
  const folded = await openToolsIfFolded(page, mix);
  if (await mix.isVisible()) {
    await mix.click();
    const sheet = page.getByRole("dialog", { name: "Mix", exact: true });
    await expect(sheet).toBeVisible();
    await sheet
      .getByRole("button", { name: /^Solo / })
      .first()
      .click();
    await sheet.getByRole("button", { name: "Close", exact: true }).click();
    await expect(sheet).toBeHidden();
    return;
  }
  if (folded) await closeTools(page);
  await headers.locator(".sys-track-main").first().click();
  await runPaletteCommand(page, "Toggle track solo");
}

export async function clearIsReachable(page: Page) {
  const bar = player(page);
  const play = bar.getByRole("button", { name: /^(Play|Pause)$/ });
  const clear = bar.getByRole("button", { name: "Clear solo" });
  await play.focus();
  let reached = false;
  for (let i = 0; i < 40 && !reached; i++) {
    await page.keyboard.press("Tab");
    reached = await clear.evaluate((el) => el === document.activeElement);
  }
  expect(reached).toBe(true);
  await page.keyboard.press("Enter");
  await expect(bar.locator(".sys-player-solo")).toHaveCount(0);
  await expect(play).toBeFocused();
}

const NEIGHBOURS = [
  ".sys-player-time, .sys-player-now",
  ".sys-player-expand",
  ".sys-player-cuts",
  ".sys-player-ab",
  ".sys-player-comment",
  ".sys-player-hear",
  ".sys-player-hear-more",
  ".sys-player-following",
  ".sys-player-mix",
  ".sys-player-speed",
];

async function hitsOnly(
  target: Locator,
  points: { x: number; y: number }[],
  want: boolean,
) {
  const hits = await target.evaluate((el, pts) => {
    return pts.map((p) => {
      const hit = document.elementFromPoint(p.x, p.y);
      return hit === el || el.contains(hit)
        ? "clear"
        : `${hit?.tagName}.${hit?.className}`;
    });
  }, points);
  if (want) {
    expect(hits.map((h) => (h.includes("ui-toast") ? "clear" : h))).toEqual(
      points.map(() => "clear"),
    );
  } else {
    expect(hits).not.toContain("clear");
  }
}

export async function expectSoloVisibleAndClear(page: Page) {
  const bar = player(page);
  const pill = bar.locator(".sys-player-solo");
  await expect(pill).toHaveCount(1);
  const glyph = pill.locator("svg").first();
  const clear = bar.getByRole("button", { name: "Clear solo" });
  await expect(glyph).toBeVisible();
  await expect(clear).toBeVisible();
  const play = bar.getByRole("button", { name: /^(Play|Pause)$/ });
  const others: Locator[] = [play];
  for (const selector of NEIGHBOURS) others.push(bar.locator(selector));
  const g = await box(glyph);
  const c = await box(clear);
  let compared = 0;
  for (const other of others) {
    const count = await other.count();
    for (let i = 0; i < count; i++) {
      const item = other.nth(i);
      if (!(await item.isVisible())) continue;
      const o = await box(item);
      if (o.width < 2 || o.height < 2) continue;
      expect(overlaps(g, o), "glyph overlaps a neighbour").toBe(false);
      expect(overlaps(c, o), "clear overlaps a neighbour").toBe(false);
      compared++;
    }
  }
  expect(compared).toBeGreaterThanOrEqual(2);
  const frame = await box(bar);
  const view = page.viewportSize();
  if (!view) throw new Error("no viewport");
  for (const b of [g, c]) {
    expect(b.x).toBeGreaterThanOrEqual(frame.x - 0.5);
    expect(b.x + b.width).toBeLessThanOrEqual(frame.x + frame.width + 0.5);
    expect(b.y).toBeGreaterThanOrEqual(frame.y - 0.5);
    expect(b.y + b.height).toBeLessThanOrEqual(frame.y + frame.height + 0.5);
  }
  expect(c.x).toBeGreaterThanOrEqual(0);
  expect(c.x + c.width).toBeLessThanOrEqual(view.width);
  const cx = c.x + c.width / 2;
  const cy = c.y + c.height / 2;
  const coarse = await page.evaluate(
    () => matchMedia("(pointer: coarse)").matches,
  );
  if (coarse) {
    const half = TOUCH_TARGET / 2;
    expect(cx - half).toBeGreaterThanOrEqual(0);
    expect(cx + half).toBeLessThanOrEqual(view.width);
    expect(cy - half).toBeGreaterThanOrEqual(0);
    expect(cy + half).toBeLessThanOrEqual(view.height);
    const edge = half - 1;
    await hitsOnly(
      clear,
      [
        { x: cx, y: cy },
        { x: cx - edge, y: cy },
        { x: cx + edge, y: cy },
        { x: cx, y: cy - edge },
        { x: cx, y: cy + edge },
      ],
      true,
    );
    await hitsOnly(
      clear,
      [
        { x: cx - half - 2, y: cy },
        { x: cx + half + 2, y: cy },
      ],
      false,
    );
  }
}

export async function expectAvatarBadge(
  page: Page,
  kind: "solo" | "mute" | "clipped" = "solo",
) {
  const row = page.locator(".track-headers .sys-track").first();
  if (!(await row.isVisible())) return "none" as const;
  const controls = row.locator(".sys-track-controls");
  if (await controls.isVisible()) {
    const name = kind === "mute" ? /^Mute / : /^Solo /;
    await expect(row.getByRole("button", { name })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    return "controls" as const;
  }
  const badge = row.locator(".sys-track-badge");
  await expect(badge).toBeVisible();
  const icon = {
    solo: "headphones",
    mute: "volume-x",
    clipped: "triangle-alert",
  }[kind];
  await expect(badge.locator(`svg.lucide-${icon}`)).toBeVisible();
  const b = await box(badge);
  const rowBox = await box(row);
  expect(b.width).toBeGreaterThan(0);
  expect(b.x).toBeGreaterThanOrEqual(rowBox.x - 0.5);
  expect(b.x + b.width).toBeLessThanOrEqual(rowBox.x + rowBox.width + 0.5);
  return "badge" as const;
}

export async function expectCornerChipText(page: Page, oneLine: boolean) {
  const chip = page.locator(".track-headers-chrome .solo-chip");
  await expect(chip).toBeVisible();
  const m = await chip.evaluate((el) => {
    const rect = el.getBoundingClientRect();
    const spans = [...el.querySelectorAll("span:not(.solo-chip-dot)")].map(
      (s) => {
        const r = s.getBoundingClientRect();
        return {
          left: r.left,
          right: r.right,
          top: r.top,
          bottom: r.bottom,
        };
      },
    );
    return {
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      height: rect.height,
      spans,
    };
  });
  expect(m.height).toBeLessThanOrEqual(TOUCH_TARGET + 0.5);
  expect(m.spans).toHaveLength(2);
  const [state, action] = m.spans as [
    (typeof m.spans)[number],
    (typeof m.spans)[number],
  ];
  if (oneLine) {
    expect(Math.abs(state.top - action.top)).toBeLessThan(2);
    return;
  }
  expect(m.scrollWidth).toBeLessThanOrEqual(m.clientWidth);
  expect(m.scrollHeight).toBeLessThanOrEqual(m.clientHeight);
  expect(action.top).toBeGreaterThan(state.bottom - 2);
  for (const s of m.spans) {
    expect(s.left).toBeGreaterThanOrEqual(m.left - 0.5);
    expect(s.right).toBeLessThanOrEqual(m.right + 0.5);
    expect(s.top).toBeGreaterThanOrEqual(m.top - 0.5);
    expect(s.bottom).toBeLessThanOrEqual(m.bottom + 0.5);
  }
}
