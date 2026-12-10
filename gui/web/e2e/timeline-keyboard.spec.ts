import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { playButton } from "./playback";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

const WALK_LIMIT = 100;
const REFERENCE_CUTS = [15.2, 16.2, 17.2, 12, 10, 2, 20];
const MAX_TIMELINE_ITEM_STOPS = 1 + REFERENCE_CUTS.length;
const GUEST_CUT = 30;
const TIMELINE_ITEM = "button.clip-hit, button.pending-hit";

test.use({ viewport: { width: 1280, height: 800 } });

function suggestionsProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  const cut = (id: string, trackId: string, at: number) => ({
    id,
    track_id: trackId,
    type: "remove",
    start: at,
    end: at + 0.4,
    proposal_origin: "programmatic",
    boundary_intent: "programmatic",
    reason: "Filler word",
    applied: false,
    review_required: true,
  });
  data.editorial.edit_decisions = [
    ...REFERENCE_CUTS.map((at, index) => cut(`ref-${index}`, "reference", at)),
    cut("guest-0", "guest", GUEST_CUT),
  ];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

async function withTimeline(
  page: Page,
  run: (projectPath: string) => Promise<void>,
) {
  await withShareableProject(
    async (projectPath) => {
      await openProject(page, projectPath, { stage: "edit" });
      await expect(page.locator(TIMELINE_ITEM).first()).toBeAttached();
      await run(projectPath);
    },
    undefined,
    suggestionsProject,
  );
}

const invite = (page: Page) =>
  page.getByRole("button", { name: "Invite", exact: true });

const focusedLabel = (page: Page) =>
  page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? "");

const focusedMatches = (page: Page, selector: string) =>
  page.evaluate((s) => document.activeElement?.matches(s) ?? false, selector);

async function tabUntil(page: Page, selector: string): Promise<number> {
  for (let presses = 1; presses <= WALK_LIMIT; presses++) {
    await page.keyboard.press("Tab");
    if (await focusedMatches(page, selector)) return presses;
  }
  throw new Error(`Tab never reached ${selector}`);
}

async function focusFirstClip(page: Page) {
  await invite(page).focus();
  await tabUntil(page, "button.clip-hit");
  await expect(page.locator("button.clip-hit:focus")).toHaveCount(1);
}

const laneOfFocus = (page: Page) =>
  page.evaluate(
    () =>
      document.activeElement
        ?.closest(".lane-row")
        ?.getAttribute("data-track-id") ?? null,
  );

const playerNow = (page: Page) => page.locator(".sys-player-now");

test("the timeline needs few Tab stops from Invite to Play", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    await invite(page).focus();
    await expect(invite(page)).toBeFocused();
    let presses = 0;
    let itemStops = 0;
    while (!(await focusedMatches(page, "button[aria-label='Play']"))) {
      presses++;
      if (presses > WALK_LIMIT) throw new Error("Tab never reached Play");
      await page.keyboard.press("Tab");
      if (await focusedMatches(page, TIMELINE_ITEM)) itemStops++;
    }
    await expect(playButton(page)).toBeFocused();
    expect(itemStops).toBeLessThanOrEqual(MAX_TIMELINE_ITEM_STOPS);
  });
});

test("Tab through the active lane follows time order", async ({ page }) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    const labels: string[] = [await focusedLabel(page)];
    for (let step = 0; step < WALK_LIMIT; step++) {
      await page.keyboard.press("Tab");
      if (!(await focusedMatches(page, TIMELINE_ITEM))) break;
      labels.push(await focusedLabel(page));
    }
    expect(labels).toHaveLength(1 + REFERENCE_CUTS.length);
    expect(labels[0]).toMatch(/^Select reference clip/);
    const seconds = labels.slice(1).map((label) => {
      const [, minutes, secs] = /(\d+):(\d{2})\D*$/.exec(label) ?? [];
      return Number(minutes) * 60 + Number(secs);
    });
    expect(seconds).toEqual([...seconds].sort((a, b) => a - b));
    expect(seconds).toEqual([2, 10, 12, 15, 16, 17, 20]);
  });
});

test("PageDown jumps within the active lane and stops at the last item, PageUp goes back", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    await page.keyboard.press("PageDown");
    await expect.poll(() => focusedLabel(page)).toMatch(/0:20$/);
    expect(await laneOfFocus(page)).toBe("reference");
    await page.keyboard.press("PageDown");
    await expect.poll(() => focusedLabel(page)).toMatch(/0:20$/);
    await page.keyboard.press("PageUp");
    await expect
      .poll(() => focusedLabel(page))
      .toMatch(/^Select reference clip/);
  });
});

test("Tab after PageDown leaves the timeline", async ({ page }) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    await page.keyboard.press("PageDown");
    await expect.poll(() => focusedLabel(page)).toMatch(/0:20$/);
    await page.keyboard.press("Tab");
    expect(await focusedMatches(page, TIMELINE_ITEM)).toBe(false);
  });
});

test("Up and Down move between lanes", async ({ page }) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    expect(await laneOfFocus(page)).toBe("reference");
    await page.keyboard.press("ArrowDown");
    await expect.poll(() => laneOfFocus(page)).toBe("guest");
    await page.keyboard.press("ArrowUp");
    await expect.poll(() => laneOfFocus(page)).toBe("reference");
  });
});

test("Down lands on the item that covers the start, and Up returns to where it left", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    for (let step = 0; step < 4; step++) await page.keyboard.press("Tab");
    await expect.poll(() => focusedLabel(page)).toMatch(/0:15$/);
    await page.keyboard.press("ArrowDown");
    await expect.poll(() => focusedLabel(page)).toMatch(/^Select guest clip/);
    await page.keyboard.press("ArrowUp");
    await expect.poll(() => focusedLabel(page)).toMatch(/0:15$/);
  });
});

test("clicking a clip moves focus off a handle onto the clip", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    const clip = page.locator("button.clip-hit").first();
    await page.locator("button.trim-handle").first().focus();
    await clip.click({ position: { x: 40, y: 30 } });
    await expect(clip).toBeFocused();
  });
});

test("the timeline keeps a Tab stop after the focused lane loses its last item", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    const guestLane = '.lane-row[data-track-id="guest"]';
    await page.locator(`${guestLane} button.pending-hit`).focus();
    await page.keyboard.press("Enter");
    await page
      .getByRole("button", { name: "Keep", exact: true })
      .first()
      .click();
    await expect(page.locator(`${guestLane} button.pending-hit`)).toHaveCount(
      0,
    );
    await page.locator(`${guestLane} button.clip-hit`).click({
      position: { x: 40, y: 30 },
    });
    await page.keyboard.press("Delete");
    await expect(page.locator(`${guestLane} button.clip-hit`)).toHaveCount(0);
    await expect(
      page.locator(`:is(${TIMELINE_ITEM})[tabindex="0"]`),
    ).not.toHaveCount(0);
  });
});

test("the Tab stop follows the lane that Down moved into", async ({ page }) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    await page.keyboard.press("ArrowDown");
    await expect.poll(() => laneOfFocus(page)).toBe("guest");
    await expect(
      page.locator(
        '.lane-row[data-track-id="reference"] :is(button.clip-hit, button.pending-hit)[tabindex="0"]',
      ),
    ).toHaveCount(0);
  });
});

test("] reaches a handle, an arrow trims it and Escape returns to the clip", async ({
  page,
}) => {
  await withTimeline(page, async (projectPath) => {
    await focusFirstClip(page);
    await page.keyboard.press("]");
    await expect(page.locator("button.trim-handle:focus")).toHaveCount(1);
    const startOf = () =>
      JSON.parse(fs.readFileSync(projectPath, "utf8")).timeline.clips[0]
        .source_start as number;
    const before = startOf();
    await page.keyboard.press("ArrowRight");
    await expect.poll(startOf).toBeGreaterThan(before);
    await page.keyboard.press("Escape");
    await expect(page.locator("button.clip-hit:focus")).toHaveCount(1);
  });
});

test("Left and Right still nudge the playhead from a clip", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    await focusFirstClip(page);
    const before = await playerNow(page).innerText();
    await page.keyboard.press("ArrowRight");
    await expect(playerNow(page)).not.toHaveText(before);
    await expect(page.locator("button.clip-hit:focus")).toHaveCount(1);
    await page.keyboard.press("ArrowLeft");
    await expect(playerNow(page)).toHaveText(before);
  });
});

test("the Deselect all tracks bar is not reachable by Tab", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    await invite(page).focus();
    const seen: string[] = [];
    for (let step = 0; step < WALK_LIMIT; step++) {
      await page.keyboard.press("Tab");
      seen.push(await focusedLabel(page));
      if (await focusedMatches(page, "button[aria-label='Play']")) break;
    }
    expect(seen.at(-1)).toBe("Play");
    expect(seen).not.toContain("Deselect all tracks");
    await expect(
      page.getByRole("button", { name: "Deselect all tracks" }),
    ).toHaveAttribute("tabindex", "-1");
    const bar = await page
      .getByRole("button", { name: "Deselect all tracks" })
      .evaluate((el) => {
        const style = getComputedStyle(el);
        return {
          border: style.borderTopWidth,
          background: style.backgroundColor,
          height: el.getBoundingClientRect().height,
        };
      });
    expect(bar.border).toBe("0px");
    expect(bar.background).toBe("rgba(0, 0, 0, 0)");
    expect(bar.height).toBeGreaterThan(0);
  });
});

test("M mutes no track when a suggestion is selected and the palette hands focus back to another header", async ({
  page,
}) => {
  await withTimeline(page, async () => {
    const solo = page.getByRole("button", { name: "Solo reference" });
    const mute = (name: string) =>
      page.getByRole("button", { name: `Mute ${name}`, exact: true });
    const hit = page.locator(
      '.lane-row[data-track-id="guest"] button.pending-hit',
    );
    const at = await hit.boundingBox();
    if (!at) throw new Error("no suggestion box");
    await page.mouse.click(at.x + at.width / 2, at.y + at.height / 2);
    await expect(hit).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "reference", exact: true }).hover();
    await solo.click();
    await solo.click();
    await expect(solo).toBeFocused();
    await page.keyboard.press("/");
    await expect(solo).not.toBeFocused();
    await page.keyboard.press("Escape");
    await expect(solo).toBeFocused();
    await page.keyboard.press("m");
    await expect(mute("reference")).toHaveAttribute("aria-pressed", "false");
    await expect(mute("guest")).toHaveAttribute("aria-pressed", "false");
  });
});
