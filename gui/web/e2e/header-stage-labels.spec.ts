import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  type Browser,
  type BrowserContextOptions,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { fontsReady } from "./fontsReady";
import { createEpisodeFromHome, openHome } from "./home";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  clickHostTransport,
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
} from "./recordRoom";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { goToStage, openProject, saveStatus, stageTab } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

type Viewport = { width: number; height: number };

const LABELS = ["Record", "Prepare", "Edit", "Review", "Deliver"] as const;
const NAME_14 = "Episode Eleven";
const NAME_60 = "The Long Conversation About Everything We Never Finished Talk";
const FLOOR_PX = 84;
const TOUCH_MIN = 44;
const TEXT = { 100: 16, 150: 24, 200: 32 } as const;
type Text = keyof typeof TEXT;

const TABLET_FROM = [
  { width: 768, height: 1024 },
  { width: 820, height: 1180 },
  { width: 834, height: 1194 },
  { width: 1024, height: 768 },
  { width: 1180, height: 820 },
] as const;
const DESKTOP: Viewport = { width: 1280, height: 800 };
const PHONE_SHELL_EDGE: Viewport = { width: 744, height: 1133 };
const PHONE: Viewport = { width: 390, height: 844 };

type Case = { viewport: Viewport; touch: boolean; text: Text };

const SAVE_LIGHT_TRIMS_LABELS = (c: Case): boolean =>
  c.viewport.width === 768 && c.text === 100;
const NAME_14_TRUNCATES = (c: Case): boolean =>
  (c.viewport.width === 768 && c.text === 200) ||
  (c.viewport.width === 820 && c.text === 200) ||
  (c.viewport.width === 834 && c.text === 100) ||
  (c.viewport.width === 1024 && c.text === 100);
const NAME_CHARACTERS = (c: Case): number =>
  c.viewport.width === 768 && c.text === 200 ? 10 : 12;

const CASES: Case[] = [
  ...TABLET_FROM.flatMap((viewport) =>
    ([100, 200] as const).map((text) => ({ viewport, touch: true, text })),
  ),
  { viewport: TABLET_FROM[1], touch: true, text: 150 },
  { viewport: DESKTOP, touch: false, text: 100 },
  { viewport: DESKTOP, touch: false, text: 200 },
];

const GUARDS: Case[] = [
  { viewport: PHONE_SHELL_EDGE, touch: true, text: 100 },
  { viewport: PHONE_SHELL_EDGE, touch: true, text: 200 },
  { viewport: PHONE, touch: true, text: 100 },
];

type Rect = {
  left: number;
  right: number;
  top: number;
  bottom: number;
  width: number;
  height: number;
};

type Snapshot = {
  innerWidth: number;
  pageScrollWidth: number;
  host: Rect;
  header: Rect & { scrollWidth: number; clientWidth: number };
  stages: Rect | null;
  tabs: Rect[];
  labels: Array<{
    text: string;
    rect: Rect;
    clipped: boolean;
    outsideTab: boolean;
    overflows: boolean;
  }>;
  barLabels: number;
  title: null | {
    text: string;
    rect: Rect;
    scrollWidth: number;
    clientWidth: number;
    overflow: string;
    textOverflow: string;
    fitting: number;
    firstLeft: number;
    scrollLeft: number;
  };
  crowd: string[];
  outside: string[];
};

async function snapshot(page: Page): Promise<Snapshot> {
  return page.evaluate(() => {
    const rectOf = (el: Element) => {
      const b = el.getBoundingClientRect();
      return {
        left: b.left,
        right: b.right,
        top: b.top,
        bottom: b.bottom,
        width: b.width,
        height: b.height,
      };
    };
    const hostEl = document.querySelector(".sys-app-header-host")!;
    const headerEl = document.querySelector<HTMLElement>(".sys-app-header")!;
    const stagesEl = document.querySelector(".sys-header-stages");
    const shown = (el: Element | null) => {
      if (!el) return false;
      const b = el.getBoundingClientRect();
      return b.width > 1 && b.height > 1;
    };
    const tabEls = [
      ...document.querySelectorAll(".sys-header-stages [role=tab]"),
    ].filter(shown);
    const labelEls = [
      ...document.querySelectorAll(".sys-header-stages .sys-stage-label"),
    ];
    const labels = labelEls.map((el) => {
      const cs = getComputedStyle(el);
      const b = el.getBoundingClientRect();
      const tab = el.closest("[role=tab]")!.getBoundingClientRect();
      return {
        text: el.textContent?.trim() ?? "",
        rect: rectOf(el),
        clipped:
          b.width <= 8 ||
          b.height <= 8 ||
          cs.clipPath !== "none" ||
          cs.visibility === "hidden" ||
          cs.display === "none",
        outsideTab: b.left < tab.left - 0.5 || b.right > tab.right + 0.5,
        overflows:
          (el as HTMLElement).scrollWidth >
          (el as HTMLElement).clientWidth + 0.5,
      };
    });
    const titleEl = document.querySelector<HTMLElement>(
      ".sys-app-header-host .sys-header-project .sys-header-title",
    );
    let title: Snapshot["title"] = null;
    if (titleEl) {
      const tr = titleEl.getBoundingClientRect();
      const cs = getComputedStyle(titleEl);
      const node = titleEl.firstChild;
      const text = titleEl.textContent ?? "";
      let fitting = 0;
      let firstLeft = tr.left;
      if (node && node.nodeType === Node.TEXT_NODE) {
        const range = document.createRange();
        for (let i = 0; i < text.length; i += 1) {
          range.setStart(node, i);
          range.setEnd(node, i + 1);
          const cb = range.getBoundingClientRect();
          if (i === 0) firstLeft = cb.left;
          if (cb.right <= tr.right + 0.5) fitting += 1;
        }
      }
      title = {
        text,
        rect: rectOf(titleEl),
        scrollWidth: titleEl.scrollWidth,
        clientWidth: titleEl.clientWidth,
        overflow: cs.overflow,
        textOverflow: cs.textOverflow,
        fitting,
        firstLeft,
        scrollLeft: titleEl.scrollLeft,
      };
    }
    const parts = [
      ...hostEl.querySelectorAll(
        ".sys-header-project, .sys-save, .sys-header-history button, .sys-header-stages [role=tab], .sys-header-right button, .sys-header-people",
      ),
    ].filter((el) => shown(el) && !el.closest(".sys-coach-tip"));
    const name = (el: Element) =>
      (
        el.getAttribute("aria-label") ||
        el.textContent ||
        el.className.toString()
      )
        .trim()
        .slice(0, 24);
    const crowd: string[] = [];
    for (const [i, a] of parts.entries()) {
      for (const b of parts.slice(i + 1)) {
        if (a.contains(b) || b.contains(a)) continue;
        const p = a.getBoundingClientRect();
        const q = b.getBoundingClientRect();
        const w = Math.min(p.right, q.right) - Math.max(p.left, q.left);
        const h = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top);
        if (w > 0.5 && h > 0.5)
          crowd.push(
            `"${name(a)}" and "${name(b)}" overlap ${w.toFixed(1)}x${h.toFixed(1)}`,
          );
      }
    }
    const hostRect = hostEl.getBoundingClientRect();
    const outside = parts
      .filter((el) => {
        const b = el.getBoundingClientRect();
        return (
          b.left < hostRect.left - 0.5 ||
          b.right > hostRect.right + 0.5 ||
          b.top < hostRect.top - 0.5 ||
          b.bottom > hostRect.bottom + 0.5
        );
      })
      .map((el) => `"${name(el)}" leaves the header`);
    return {
      innerWidth: window.innerWidth,
      pageScrollWidth: document.documentElement.scrollWidth,
      host: rectOf(hostEl),
      header: {
        ...rectOf(headerEl),
        scrollWidth: headerEl.scrollWidth,
        clientWidth: headerEl.clientWidth,
      },
      stages: stagesEl && shown(stagesEl) ? rectOf(stagesEl) : null,
      tabs: tabEls.map(rectOf),
      labels,
      barLabels: [
        ...document.querySelectorAll(".stage-frame-tabs .sys-stage-label"),
      ].filter(shown).length,
      title,
      crowd,
      outside,
    };
  });
}

async function settled(page: Page): Promise<void> {
  await fontsReady(page);
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
}

async function measured(
  page: Page,
  check: (s: Snapshot) => string[],
): Promise<string[]> {
  let last: string[] = [];
  try {
    await expect
      .poll(
        async () => {
          last = check(await snapshot(page));
          return last.length;
        },
        { timeout: 2_000 },
      )
      .toBe(0);
  } catch {
    return last;
  }
  return [];
}

function labelProblems(s: Snapshot): string[] {
  const out: string[] = [];
  if (s.labels.length !== 5)
    out.push(`${s.labels.length} header labels, want 5`);
  for (const [i, label] of s.labels.entries()) {
    const want = LABELS[i];
    if (label.text !== want)
      out.push(`label ${i} reads "${label.text}", want "${want}"`);
    if (label.clipped)
      out.push(
        `${label.text} label is clipped (${label.rect.width.toFixed(1)}x${label.rect.height.toFixed(1)})`,
      );
    if (label.outsideTab) out.push(`${label.text} label sticks out of its tab`);
    if (!label.clipped && label.overflows)
      out.push(`${label.text} label overflows its own box`);
  }
  return out;
}

function layoutProblems(s: Snapshot, viewportWidth: number): string[] {
  const out = [...s.crowd, ...s.outside];
  if (s.header.scrollWidth > s.header.clientWidth + 0.5)
    out.push(
      `header scrolls: ${s.header.scrollWidth} > ${s.header.clientWidth}`,
    );
  if (s.pageScrollWidth > viewportWidth + 0.5)
    out.push(`page scrolls sideways: ${s.pageScrollWidth} > ${viewportWidth}`);
  return out;
}

function tabProblems(s: Snapshot): string[] {
  const out: string[] = [];
  if (s.tabs.length !== 5) out.push(`${s.tabs.length} header tabs, want 5`);
  for (const [i, tab] of s.tabs.entries()) {
    if (tab.width < TOUCH_MIN - 0.5 || tab.height < TOUCH_MIN - 0.5)
      out.push(
        `${LABELS[i]} tab is ${tab.width.toFixed(1)}x${tab.height.toFixed(1)}, under ${TOUCH_MIN}`,
      );
  }
  return out;
}

function degradedOnlyPrepare(s: Snapshot): string[] {
  const shown = s.labels
    .filter((label) => !label.clipped)
    .map((label) => label.text);
  const rest = labelProblems(s).filter((p) => !/ label is clipped \(/.test(p));
  return shown.join(",") === "Prepare"
    ? rest
    : [...rest, `visible labels are ${shown.join(", ")}, want Prepare`];
}

function longNameProblems(
  s: Snapshot,
  name: string,
  characters = 12,
): string[] {
  const t = s.title;
  if (!t) return ["no project title in the header"];
  const out: string[] = [];
  if (t.text !== name) out.push(`title reads "${t.text}", want "${name}"`);
  if (t.rect.width < FLOOR_PX - 0.5)
    out.push(`name box is ${t.rect.width.toFixed(1)} px, under ${FLOOR_PX}`);
  if (t.fitting < Math.min(characters, name.length))
    out.push(`only ${t.fitting} characters fit, want ${characters}`);
  if (t.scrollWidth > t.clientWidth + 0.5) {
    if (t.overflow !== "hidden" || t.textOverflow !== "ellipsis")
      out.push(
        `overflowing name is ${t.overflow}/${t.textOverflow}, not an ellipsis`,
      );
    if (t.scrollLeft !== 0 || t.firstLeft < t.rect.left - 0.5)
      out.push("name is cut at its start");
  }
  return out;
}

function wholeNameProblems(s: Snapshot, name: string): string[] {
  const t = s.title;
  if (!t) return ["no project title in the header"];
  const out: string[] = [];
  if (t.text !== name) out.push(`title reads "${t.text}", want "${name}"`);
  if (t.scrollWidth > t.clientWidth + 0.5)
    out.push(
      `${name.length}-character name is truncated: ${t.scrollWidth} > ${t.clientWidth}`,
    );
  return out;
}

async function withEpisode(
  browser: Browser,
  options: BrowserContextOptions,
  name: string,
  body: (page: Page) => Promise<void>,
): Promise<void> {
  assertDisposableE2eProject(e2eProjectPath);
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-header-labels-"),
  );
  const registered = registerE2eCleanupWorkspace(workspaceDir);
  if (!registered) {
    fs.rmSync(workspaceDir, { recursive: true, force: true });
    throw new Error("E2E workspace cleanup registration unavailable");
  }
  const context = await browser.newContext(options);
  try {
    const page = await context.newPage();
    await openHome(page);
    await createEpisodeFromHome(page, { name, workspaceDir });
    const invite = page.getByRole("dialog", { name: "Invite" });
    await expect(invite).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(invite).toHaveCount(0);
    await expect(saveStatus(page)).toBeAttached();
    await goToStage(page, "prepare");
    await body(page);
  } finally {
    await context.close();
    await switchE2eProject(e2eProjectPath);
  }
}

function contextFor(c: Case): BrowserContextOptions {
  return {
    viewport: c.viewport,
    ...(c.touch ? { isMobile: true, hasTouch: true } : {}),
  };
}

function describeCase(c: Case): string {
  return `${c.viewport.width}x${c.viewport.height} ${c.touch ? "tablet" : "desktop"} at ${c.text}% text`;
}

async function setText(page: Page, text: Text): Promise<void> {
  if (text !== 100) await setRootFontSize(page, TEXT[text]);
  await settled(page);
}

// The header is measured in fractional pixels (the 84 px name floor is "about
// 12 characters", read with a 0.5 px tolerance). Chromium's headless shell on
// Linux hints full by default, which rounds every glyph advance to a whole
// pixel; in the CI container that took the live-pill name box at 768 px from
// 83.67 to 83.0, while a real iPad lays text out at fractional advances. Pin
// them so the measurement does not depend on the host's hinting.
test.use({
  launchOptions: {
    args: [...CHROMIUM_FAKE_MEDIA_ARGS, "--font-render-hinting=none"],
  },
});

test.describe("header stage labels: tablet and desktop widths", () => {
  for (const c of CASES) {
    test(`${SAVE_LIGHT_TRIMS_LABELS(c) ? "only Prepare keeps its label" : "all five labels"}, a readable long name and a clean header, ${describeCase(c)}`, async ({
      browser,
    }) => {
      await withEpisode(browser, contextFor(c), NAME_60, async (page) => {
        await setText(page, c.text);
        const width = c.viewport.width;
        expect
          .soft(
            await measured(
              page,
              SAVE_LIGHT_TRIMS_LABELS(c)
                ? (s) => degradedOnlyPrepare(s)
                : labelProblems,
            ),
            "labels",
          )
          .toEqual([]);
        expect
          .soft(
            await measured(page, (s) =>
              longNameProblems(s, NAME_60, NAME_CHARACTERS(c)),
            ),
            "60-character name",
          )
          .toEqual([]);
        expect
          .soft(
            await measured(page, (s) => layoutProblems(s, width)),
            "overlap and overflow",
          )
          .toEqual([]);
        if (c.touch) {
          expect
            .soft(await measured(page, tabProblems), "tab size")
            .toEqual([]);
        }
      });
    });

    test(`a 14-character name is not cut where the header has room${NAME_14_TRUNCATES(c) ? " (the Save light leaves the name only part of its width here, cut with an ellipsis)" : ""}, ${describeCase(c)}`, async ({
      browser,
    }) => {
      await withEpisode(browser, contextFor(c), NAME_14, async (page) => {
        await setText(page, c.text);
        const roomy =
          (c.viewport.width >= 820 || c.text !== 100) && !NAME_14_TRUNCATES(c);
        const labels = SAVE_LIGHT_TRIMS_LABELS(c)
          ? degradedOnlyPrepare
          : labelProblems;
        expect
          .soft(
            await measured(page, (s) =>
              roomy
                ? [...labels(s), ...wholeNameProblems(s, NAME_14)]
                : [
                    ...labels(s),
                    ...longNameProblems(s, NAME_14, NAME_CHARACTERS(c)),
                  ],
            ),
            "labels and 14-character name",
          )
          .toEqual([]);
      });
    });
  }
});

test.describe("header stage labels: phone shell stays as it is", () => {
  for (const c of GUARDS) {
    test(`not all labels in the header and nothing new overflows, ${describeCase(c)}`, async ({
      browser,
    }) => {
      await withEpisode(browser, contextFor(c), NAME_60, async (page) => {
        await setText(page, c.text);
        const width = c.viewport.width;
        const problems = await measured(page, (s) => {
          const out = layoutProblems(s, width);
          const shown = s.labels.filter((l) => !l.clipped).length;
          if (shown >= 5)
            out.push(`${shown} header labels are shown, want fewer than 5`);
          if (s.title && s.title.rect.width < 36)
            out.push(
              `name box is ${s.title.rect.width.toFixed(1)} px, under 36`,
            );
          return out;
        });
        expect(problems).toEqual([]);
      });
    });
  }

  test("390 wide: no header stage list and five labelled bottom tabs", async ({
    browser,
  }) => {
    await withEpisode(
      browser,
      contextFor(GUARDS[2]!),
      NAME_14,
      async (page) => {
        await settled(page);
        const problems = await measured(page, (s) => {
          const out: string[] = [];
          if (s.stages) out.push("the header shows a stage list on a phone");
          if (s.barLabels !== 5)
            out.push(`${s.barLabels} bottom-bar labels, want 5`);
          return out;
        });
        expect(problems).toEqual([]);
      },
    );
  });
});

test.describe("header stage labels: 1100 px and wider at 100% keep today's rects", () => {
  test("1180 tablet: five 88 px segments, centred list, 48 px header", async ({
    browser,
  }) => {
    const c: Case = { viewport: TABLET_FROM[4], touch: true, text: 100 };
    await withEpisode(browser, contextFor(c), NAME_14, async (page) => {
      await settled(page);
      const problems = await measured(page, (s) => {
        const out = labelProblems(s);
        for (const [i, tab] of s.tabs.entries())
          if (Math.abs(tab.width - 88) > 1)
            out.push(
              `${LABELS[i]} tab is ${tab.width.toFixed(1)} wide, was 88`,
            );
        if (Math.abs(s.header.height - 48) > 1)
          out.push(`header is ${s.header.height.toFixed(1)} tall, was 48`);
        const list = s.stages;
        if (!list) out.push("no stage list");
        else if (
          Math.abs((list.left + list.right) / 2 - s.innerWidth / 2) > 1.5
        )
          out.push("stage list is not centred");
        return out;
      });
      expect(problems).toEqual([]);
    });
  });

  test("1280 desktop: five 96 px segments, centred list", async ({
    browser,
  }) => {
    const c: Case = { viewport: DESKTOP, touch: false, text: 100 };
    await withEpisode(browser, contextFor(c), NAME_14, async (page) => {
      await settled(page);
      const problems = await measured(page, (s) => {
        const out = labelProblems(s);
        for (const [i, tab] of s.tabs.entries())
          if (Math.abs(tab.width - 96) > 1)
            out.push(
              `${LABELS[i]} tab is ${tab.width.toFixed(1)} wide, was 96`,
            );
        const list = s.stages;
        if (!list) out.push("no stage list");
        else if (
          Math.abs((list.left + list.right) / 2 - s.innerWidth / 2) > 1.5
        )
          out.push("stage list is not centred");
        return out;
      });
      expect(problems).toEqual([]);
    });
  });
});

test.describe("header stage labels: live resize", () => {
  test("820 to 1024 and back keeps every label and a clean header", async ({
    browser,
  }) => {
    const c: Case = { viewport: TABLET_FROM[1], touch: true, text: 100 };
    await withEpisode(browser, contextFor(c), NAME_60, async (page) => {
      await settled(page);
      for (const viewport of [TABLET_FROM[1], TABLET_FROM[3], TABLET_FROM[1]]) {
        await page.setViewportSize(viewport);
        await settled(page);
        expect
          .soft(
            await measured(page, (s) => [
              ...labelProblems(s),
              ...longNameProblems(s, NAME_60),
              ...layoutProblems(s, viewport.width),
              ...tabProblems(s),
            ]),
            `after resizing to ${viewport.width}`,
          )
          .toEqual([]);
      }
    });
  });
});

test.describe("header stage labels: busy header states on a tablet", () => {
  const WIDTHS = [
    TABLET_FROM[0],
    TABLET_FROM[1],
    TABLET_FROM[2],
    TABLET_FROM[3],
  ];

  const STAGES = ["record", "prepare", "edit", "review", "deliver"] as const;

  async function namesIntact(page: Page, when: string): Promise<void> {
    for (const [i, stage] of STAGES.entries()) {
      await expect
        .soft(stageTab(page, stage), `${when}: ${LABELS[i]} tab name`)
        .toHaveAccessibleName(new RegExp(`^${LABELS[i]}\\b`));
    }
  }

  function degradedProblems(s: Snapshot, want: readonly string[]): string[] {
    const shown = s.labels
      .filter((label) => !label.clipped)
      .map((label) => label.text);
    return shown.join(",") === want.join(",")
      ? []
      : [`visible labels are ${shown.join(", ")}, want ${want.join(", ")}`];
  }

  async function sweep(
    page: Page,
    label: string,
    options: {
      labelsFrom: number;
      below?: (width: number) => readonly string[];
    },
  ): Promise<void> {
    for (const text of [100, 200] as const) {
      for (const viewport of WIDTHS) {
        if (text === 200 && viewport.width !== 820) continue;
        await page.setViewportSize(viewport);
        await setText(page, text);
        const allLabels = viewport.width >= options.labelsFrom || text === 200;
        const problems = await measured(page, (s) => [
          ...(allLabels
            ? labelProblems(s)
            : degradedProblems(
                s,
                options.below?.(viewport.width) ?? ["Prepare"],
              )),
          ...layoutProblems(s, viewport.width),
          ...tabProblems(s),
          ...(s.title && s.title.rect.width < FLOOR_PX - 0.5
            ? [
                `name box is ${s.title.rect.width.toFixed(1)} px, under ${FLOOR_PX}`,
              ]
            : []),
        ]);
        const when = `${label} at ${viewport.width} and ${text}% text`;
        expect.soft(problems, when).toEqual([]);
        await namesIntact(page, when);
      }
    }
  }

  test("a live Record take pill", async ({ browser }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [
          { viewport: TABLET_FROM[1], isMobile: true, hasTouch: true },
          { viewport: DESKTOP },
        ],
        async ([host, guest]) => {
          await markSharecutE2e(host);
          await markSharecutE2e(guest);
          await openProject(host, projectPath, { query: "&e2e=1" });
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);
          await joinAsGuest(guest, room.guest.token, "Ava");
          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Record", exact: true }),
            projectPath,
            "Start",
            "recording",
          );
          await goToStage(host, "prepare");
          await expect(stageTab(host, "record")).toHaveAccessibleName(
            /^Record Live\b/,
          );
          await expect(
            stageTab(host, "record").locator(".sys-stage-badge--pill"),
          ).toBeVisible();
          await sweep(host, "live take pill", {
            labelsFrom: TABLET_FROM[3].width,
            below: (width) =>
              width > TABLET_FROM[0].width
                ? ["Prepare", "Edit", "Review", "Deliver"]
                : ["Prepare"],
          });
        },
      );
    });
  });

  test("three people, one avatar", async ({ browser }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [
          { viewport: TABLET_FROM[1], isMobile: true, hasTouch: true },
          { viewport: DESKTOP },
          { viewport: DESKTOP },
          { viewport: DESKTOP },
        ],
        async ([host, ...peers]) => {
          await openProject(host, projectPath, { stage: "prepare" });
          for (const peer of peers) await openProject(peer, projectPath);
          await expect(
            host.locator(".avatar-header .avatar-face:visible"),
          ).toHaveCount(1);
          await sweep(host, "three people, one avatar", {
            labelsFrom: TABLET_FROM[3].width,
          });
        },
      );
    });
  });

  test("three people, three avatars on a wide tablet", async ({ browser }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [
          { viewport: TABLET_FROM[4], isMobile: true, hasTouch: true },
          { viewport: DESKTOP },
          { viewport: DESKTOP },
          { viewport: DESKTOP },
        ],
        async ([host, ...peers]) => {
          await openProject(host, projectPath, { stage: "prepare" });
          for (const peer of peers) await openProject(peer, projectPath);
          await expect(
            host.locator(".avatar-header .avatar-face:visible"),
          ).toHaveCount(3);
          await sweep(host, "three people, three avatars on a wide tablet", {
            labelsFrom: TABLET_FROM[3].width,
          });
        },
      );
    });
  });

  test("Save failed", async ({ browser }) => {
    const context = await browser.newContext({
      viewport: TABLET_FROM[1],
      isMobile: true,
      hasTouch: true,
    });
    try {
      const page = await context.newPage();
      await page.addInitScript(() => {
        indexedDB.open = () => {
          throw new Error("queue unreadable");
        };
      });
      await openProject(page, e2eProjectPath, { stage: "prepare" });
      await expect(saveStatus(page)).toContainText("Save failed");
      await sweep(page, "Save failed", {
        labelsFrom: TABLET_FROM[1].width,
      });
    } finally {
      await context.close();
    }
  });

  test("Save failed at 1180", async ({ browser }) => {
    const context = await browser.newContext({
      viewport: TABLET_FROM[4],
      isMobile: true,
      hasTouch: true,
    });
    try {
      const page = await context.newPage();
      await page.addInitScript(() => {
        indexedDB.open = () => {
          throw new Error("queue unreadable");
        };
      });
      await openProject(page, e2eProjectPath, { stage: "prepare" });
      await expect(saveStatus(page)).toContainText("Save failed");
      const problems = await measured(page, (s) => [
        ...labelProblems(s),
        ...layoutProblems(s, TABLET_FROM[4].width),
        ...tabProblems(s),
        ...(s.title && s.title.rect.width < FLOOR_PX - 0.5
          ? [
              `name box is ${s.title.rect.width.toFixed(1)} px, under ${FLOOR_PX}`,
            ]
          : []),
      ]);
      expect(problems).toEqual([]);
    } finally {
      await context.close();
    }
  });
});
