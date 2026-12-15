import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { timelineTestIds } from "../src/timeline/selectors";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject } from "./shareableProject";
import { openProject } from "./stageNav";

test.use({ reducedMotion: "reduce" });

const SIZES = [
  { name: "laptop", width: 1280, height: 800, narrowRoots: [24, 32] },
  { name: "ipad", width: 820, height: 1180, narrowRoots: [32] },
] as const;

const WIDE = { width: 2560, height: 1440 } as const;
const WIDE_PANE_REM = 30;
const DEFAULT_HEADER_REM = 10.5;
const NAME_CHARS = 8;
const DEFAULT_HEADER_PX = 168;
const HEADER_CAP_PX = 200;
const MUTED_TRACK = "sp1";
const COARSE_TARGET_PX = 44;
const EXTRA_LABELS = [
  "Host Alexandria Montgomery-Whitfield (long name)",
  "Guest",
  "Co-host Barnaby",
  "Producer Priyanka",
  MUTED_TRACK,
];

async function waitForLargeLayout(page: Page) {
  await expect
    .poll(() =>
      page
        .locator(".edit-workspace")
        .evaluate((el) => (el as HTMLElement).dataset.text),
    )
    .toBe("large");
}

async function measureRows(page: Page, chars: number) {
  return page.evaluate((count) => {
    const ctx = document.createElement("canvas").getContext("2d");
    if (!ctx) throw new Error("no canvas context");
    const inside = (inner: DOMRect, outer: DOMRect) =>
      inner.top >= outer.top - 0.5 && inner.bottom <= outer.bottom + 0.5;
    return [...document.querySelectorAll<HTMLElement>(".track-column-row")].map(
      (row) => {
        const rowBox = row.getBoundingClientRect();
        const name = row.querySelector<HTMLElement>(".sys-track-name");
        const avatar = row.querySelector<HTMLElement>(".sys-person-avatar");
        const badge = row.querySelector<HTMLElement>(".sys-track-badge--mix");
        if (!name || !avatar) throw new Error("track header without a name");
        const style = getComputedStyle(name);
        ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const nameBox = name.getBoundingClientRect();
        const avatarBox = avatar.getBoundingClientRect();
        const badgeBox = badge?.getBoundingClientRect();
        return {
          nameInside: inside(nameBox, rowBox),
          avatarInside: inside(avatarBox, rowBox) && avatarBox.height > 0,
          nameShown: nameBox.width,
          nameNeeded: ctx.measureText((name.textContent ?? "").slice(0, count))
            .width,
          muted: row.querySelector(".sys-track")?.getAttribute("data-mute"),
          badgeVisible:
            badgeBox !== undefined &&
            badgeBox.width > 0 &&
            inside(badgeBox, rowBox),
        };
      },
    );
  }, chars);
}

function expectCleanRows(rows: Awaited<ReturnType<typeof measureRows>>) {
  for (const row of rows) {
    expect(row.nameInside).toBe(true);
    expect(row.avatarInside).toBe(true);
    expect(row.nameShown).toBeGreaterThanOrEqual(row.nameNeeded);
  }
}

async function measure(page: Page) {
  return page.evaluate(
    ({ lane, chars }) => {
      const names = [
        ...document.querySelectorAll<HTMLElement>(".sys-track-name"),
      ];
      const widths = names.map((el) => {
        const style = getComputedStyle(el);
        const ctx = document.createElement("canvas").getContext("2d");
        if (!ctx) throw new Error("no canvas context");
        ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const needed = ctx.measureText(
          (el.textContent ?? "").slice(0, chars),
        ).width;
        return { shown: el.getBoundingClientRect().width, needed };
      });
      const corner = document
        .querySelector(".edit-corner")
        ?.getBoundingClientRect();
      const lanes = [
        ...document.querySelectorAll(`[data-testid="${lane}"]`),
      ].map((el) => el.getBoundingClientRect());
      const hit = (a: DOMRect, b: DOMRect) =>
        a.left < b.right &&
        a.right > b.left &&
        a.top < b.bottom &&
        a.bottom > b.top;
      return {
        widths,
        laneCount: lanes.length,
        covered: corner ? lanes.filter((r) => hit(corner, r)).length : -1,
        headerWidth: document
          .querySelector(".track-headers")
          ?.getBoundingClientRect().width,
      };
    },
    { lane: timelineTestIds.lane, chars: NAME_CHARS },
  );
}

for (const size of SIZES) {
  test.describe(`${size.name} ${size.width}x${size.height}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width: size.width, height: size.height });
      await openProject(page, e2eProjectPath);
      await expect(
        page.getByTestId(timelineTestIds.lane).first(),
      ).toBeVisible();
    });

    test("32 px root shows 8 characters of each name and keeps the lanes clear", async ({
      page,
    }) => {
      await setRootFontSize(page, 32);
      await expect
        .poll(async () => {
          const m = await measure(page);
          return (
            m.widths.length > 0 &&
            m.widths.every((w) => w.shown >= w.needed) &&
            m.covered === 0
          );
        })
        .toBe(true);
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      const m = await measure(page);
      expect(m.laneCount).toBeGreaterThan(1);
      expect(m.covered).toBe(0);
      const icons = await page
        .locator(".edit-corner-btn svg")
        .evaluateAll((els) =>
          els
            .map((el) => {
              const icon = el.getBoundingClientRect();
              const button = el.closest("button")?.getBoundingClientRect();
              return button && button.width > 0 ? icon.width / button.width : 0;
            })
            .filter((ratio) => ratio > 0),
        );
      expect(icons.length).toBeGreaterThan(0);
      for (const ratio of icons) expect(ratio).toBeGreaterThan(0.25);
      await expectPageAxeClean(page);
    });

    if (size.narrowRoots.some((root) => root === 24)) {
      test("24 px root caps a narrow pane's header column at 200 px and keeps the names", async ({
        page,
      }) => {
        await setRootFontSize(page, 24);
        await expect
          .poll(async () => {
            const m = await measure(page);
            return (
              m.widths.length > 0 && m.widths.every((w) => w.shown >= w.needed)
            );
          })
          .toBe(true);
        const m = await measure(page);
        expect(Math.round(m.headerWidth ?? 0)).toBe(HEADER_CAP_PX);
      });
    }

    test("16 px root keeps the 168 px header column", async ({ page }) => {
      await setRootFontSize(page, 16);
      const m = await measure(page);
      expect(Math.round(m.headerWidth ?? 0)).toBe(DEFAULT_HEADER_PX);
      const flags = await page.locator(".edit-workspace").evaluate((el) => ({
        text: (el as HTMLElement).dataset.text,
        corner: (el as HTMLElement).dataset.corner,
      }));
      expect(flags.text).toBeUndefined();
      expect(flags.corner).toBeUndefined();
      await expectPageAxeClean(page);
    });
  });
}

function useSevenTracks(size: { width: number; height: number }) {
  let workspaceDir = "";

  test.beforeEach(async ({ page }) => {
    const fixture = createRelocatedE2eProject("sharecut-e2e-large-text-");
    workspaceDir = fixture.workspaceDir;
    const project = JSON.parse(readFileSync(fixture.projectPath, "utf8")) as {
      timeline: {
        tracks: { id: string; label: string; muted: boolean }[];
        clips: { id: string; track_id: string }[];
      };
    };
    const track = project.timeline.tracks[1];
    const clip = project.timeline.clips.find((c) => c.track_id === track.id);
    if (!clip) throw new Error("fixture track without a clip");
    EXTRA_LABELS.forEach((label, i) => {
      const id = label === MUTED_TRACK ? MUTED_TRACK : `sp${i}`;
      project.timeline.tracks.push({
        ...track,
        id,
        label,
        muted: label === MUTED_TRACK,
      });
      project.timeline.clips.push({
        ...clip,
        id: `clip_extra_${i}`,
        track_id: id,
      });
    });
    writeFileSync(fixture.projectPath, `${JSON.stringify(project, null, 2)}\n`);
    await switchE2eProject(fixture.projectPath);
    await page.setViewportSize({ width: size.width, height: size.height });
    await openProject(page, fixture.projectPath);
    await expect(page.locator(".track-column-row")).toHaveCount(7);
  });

  test.afterEach(async () => {
    await switchE2eProject(e2eProjectPath);
    if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
  });
}

async function measureWide(page: Page) {
  return page.evaluate(() => {
    const root = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    const pane = document.querySelector(".timeline-area");
    const inside = (inner: DOMRect, outer: DOMRect) =>
      inner.left >= outer.left - 0.5 &&
      inner.right <= outer.right + 0.5 &&
      inner.top >= outer.top - 0.5 &&
      inner.bottom <= outer.bottom + 0.5;
    const rows = [
      ...document.querySelectorAll<HTMLElement>(".track-column-row"),
    ].map((row) => {
      const rowBox = row.getBoundingClientRect();
      const name = row.querySelector<HTMLElement>(".sys-track-name");
      const avatar = row.querySelector<HTMLElement>(".sys-person-avatar");
      const buttons = ["Mute", "Solo"].map((verb) => {
        const el = row.querySelector<HTMLElement>(`[aria-label^="${verb} "]`);
        const box = el?.getBoundingClientRect();
        return {
          inside: box !== undefined && box.width > 0 && inside(box, rowBox),
          clearOfName:
            box !== undefined &&
            name !== null &&
            (box.bottom <= name.getBoundingClientRect().top + 0.5 ||
              box.top >= name.getBoundingClientRect().bottom - 0.5 ||
              box.left >= name.getBoundingClientRect().right - 0.5),
        };
      });
      return {
        nameInside:
          name !== null && inside(name.getBoundingClientRect(), rowBox),
        avatarInside:
          avatar !== null && inside(avatar.getBoundingClientRect(), rowBox),
        avatarSize: avatar?.getBoundingClientRect().width ?? 0,
        buttons,
        buttonsOpaque:
          Number.parseFloat(
            getComputedStyle(row.querySelector(".sys-track-controls") ?? row)
              .opacity,
          ) === 1,
        badgeHidden:
          getComputedStyle(row.querySelector(".sys-track-badge--mix") ?? row)
            .display === "none",
      };
    });
    return {
      root,
      paneRem: (pane?.getBoundingClientRect().width ?? 0) / root,
      headerWidth: document
        .querySelector(".track-headers")
        ?.getBoundingClientRect().width,
      rows,
    };
  });
}

async function expectWideHeaders(page: Page, root: number, count: number) {
  await setRootFontSize(page, root);
  await waitForLargeLayout(page);
  await expect(page.locator(".track-column-row")).toHaveCount(count);
  const rows = page.locator(".track-column-row");
  for (let i = 0; i < count; i++) {
    await rows.nth(i).hover();
    await expect(rows.nth(i).locator(".sys-track-controls")).toHaveCSS(
      "opacity",
      "1",
    );
    const m = await measureWide(page);
    const row = m.rows[i];
    expect(m.paneRem).toBeGreaterThanOrEqual(WIDE_PANE_REM);
    expect(Math.round(m.headerWidth ?? 0)).toBe(
      Math.round(DEFAULT_HEADER_REM * root),
    );
    expect(row.nameInside).toBe(true);
    expect(row.avatarInside).toBe(true);
    expect(row.avatarSize).toBeGreaterThanOrEqual(28);
    for (const button of row.buttons) {
      expect(button.inside).toBe(true);
      expect(button.clearOfName).toBe(true);
    }
  }
}

for (const size of SIZES) {
  test.describe(`seven tracks ${size.name} ${size.width}x${size.height}`, () => {
    useSevenTracks(size);

    for (const root of size.narrowRoots) {
      test(`${root} px root keeps every header clean, names 8+ characters, and shows the muted state`, async ({
        page,
      }) => {
        await setRootFontSize(page, root);
        await waitForLargeLayout(page);
        await expect
          .poll(async () => {
            const rows = await measureRows(page, NAME_CHARS);
            return rows.every((r) => r.nameShown >= r.nameNeeded);
          })
          .toBe(true);
        const rows = await measureRows(page, NAME_CHARS);
        expect(rows).toHaveLength(7);
        expectCleanRows(rows);
        const muted = rows.filter((r) => r.muted === "saved");
        expect(muted).toHaveLength(1);
        expect(muted[0].badgeVisible).toBe(true);
        await expectPageAxeClean(page);
      });
    }
  });
}

const WIDE_CASES = [
  { ...WIDE, root: 24 },
  { ...WIDE, root: 32 },
  { width: 820, height: 1180, root: 24 },
] as const;

for (const c of WIDE_CASES) {
  test.describe(`wide pane ${c.width}x${c.height}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width: c.width, height: c.height });
      await openProject(page, e2eProjectPath);
      await expect(
        page.getByTestId(timelineTestIds.lane).first(),
      ).toBeVisible();
    });

    test(`${c.root} px root keeps develop's header with Mute and Solo`, async ({
      page,
    }) => {
      await expectWideHeaders(page, c.root, 2);
      await expectPageAxeClean(page);
    });
  });
}

test.describe(`seven tracks wide pane ${WIDE.width}x${WIDE.height}`, () => {
  useSevenTracks(WIDE);

  for (const root of [24, 32]) {
    test(`${root} px root keeps Mute and Solo clean in every header`, async ({
      page,
    }) => {
      await expectWideHeaders(page, root, 7);
      await expectPageAxeClean(page);
    });
  }
});

test.describe("coarse pointer at 32 px root", () => {
  test.use({ hasTouch: true, isMobile: false });

  test("the Script header buttons keep a 44 px target", async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await openProject(page, e2eProjectPath);
    await setRootFontSize(page, 32);
    await waitForLargeLayout(page);
    const tools = page.locator(".sys-script-tool:not(.linkish)");
    await expect(tools.first()).toBeVisible();
    const sizes = await tools.evaluateAll((els) =>
      els.map((el) => {
        const r = el.getBoundingClientRect();
        return { width: r.width, height: r.height };
      }),
    );
    expect(sizes.length).toBeGreaterThan(0);
    for (const s of sizes) {
      expect(s.width).toBeGreaterThanOrEqual(COARSE_TARGET_PX);
      expect(s.height).toBeGreaterThanOrEqual(COARSE_TARGET_PX);
    }
  });
});
