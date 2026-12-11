import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath, repoRoot } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";
import { setTheme, type Theme } from "./theme";

function seedUnsureWords(projectPath: string): void {
  const data = JSON.parse(fs.readFileSync(projectPath, "utf8"));
  for (const [trackId, indices] of [
    ["reference", [3, 24]],
    ["guest", [12]],
  ] as const) {
    const transcript = data.transcripts.per_track.find(
      (track: { track_id: string }) => track.track_id === trackId,
    );
    for (const index of indices) transcript.words[index].confidence = 0.4;
  }
  fs.writeFileSync(projectPath, `${JSON.stringify(data, null, 2)}\n`);
}

async function recordPlacement(page: Page, name: string) {
  await expect(
    page.getByRole("group", { name: "Selection actions" }),
  ).toBeVisible();
  const measured = await page.evaluate(() => {
    const word = document.querySelector<HTMLElement>(
      ".sys-script-body .sys-script-word[data-selected]",
    );
    const header = word
      ?.closest(".sys-script")
      ?.querySelector(".sys-script-header");
    const content = word?.closest(".edit-workspace");
    const bar = document.querySelector(
      '[role="group"][aria-label="Selection actions"]',
    );
    const next = document.querySelector(".sys-script-unsure");
    if (!word || !header || !bar || !next || !content)
      throw new Error("Words placement subjects are missing");
    const rect = (el: Element) => {
      const r = el.getBoundingClientRect();
      return {
        left: r.left,
        top: r.top,
        right: r.right,
        bottom: r.bottom,
        width: r.width,
        height: r.height,
      };
    };
    const wordRect = rect(word);
    const nextLine = [
      ...document.querySelectorAll<HTMLElement>(
        ".sys-script-body .sys-script-word",
      ),
    ].find((el) => el.getBoundingClientRect().top >= wordRect.bottom);
    const nextRect = rect(next);
    const hit = document.elementFromPoint(
      (nextRect.left + nextRect.right) / 2,
      (nextRect.top + nextRect.bottom) / 2,
    );
    return {
      viewport: { width: innerWidth, height: innerHeight },
      word: { ...wordRect, key: word.dataset.wordKey },
      header: rect(header),
      content: rect(content),
      bar: rect(bar),
      next: { ...nextRect, reachable: hit === next || next.contains(hit) },
      nextLine: nextLine
        ? { ...rect(nextLine), key: nextLine.dataset.wordKey }
        : null,
    };
  });
  const overlap = (a: typeof measured.bar, b: typeof measured.bar) =>
    Math.min(a.right, b.right) > Math.max(a.left, b.left) &&
    Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top);
  const directory = path.join(
    repoRoot,
    "gui/web/playwright-report/words-actionbar",
  );
  fs.mkdirSync(directory, { recursive: true });
  fs.writeFileSync(
    path.join(directory, `${name}.json`),
    `${JSON.stringify(measured, null, 2)}\n`,
  );
  await page.screenshot({ path: path.join(directory, `${name}.png`) });
  expect(overlap(measured.bar, measured.header)).toBe(false);
  expect(overlap(measured.bar, measured.word)).toBe(false);
  expect(
    measured.bar.bottom <= measured.word.top + 1 ||
      measured.bar.top >= measured.word.bottom - 1,
  ).toBe(true);
  expect(measured.next.reachable).toBe(true);
  expect(measured.bar.left).toBeGreaterThanOrEqual(0);
  expect(measured.bar.top).toBeGreaterThanOrEqual(0);
  expect(measured.bar.right).toBeLessThanOrEqual(measured.viewport.width);
  expect(measured.bar.bottom).toBeLessThanOrEqual(measured.viewport.height);
  expect(measured.bar.left).toBeGreaterThanOrEqual(measured.content.left);
  expect(measured.bar.top).toBeGreaterThanOrEqual(measured.content.top);
  expect(measured.bar.right).toBeLessThanOrEqual(measured.content.right);
  expect(measured.bar.bottom).toBeLessThanOrEqual(measured.content.bottom);
  return measured;
}

export async function checkUnsureWordJumps(
  page: Page,
  name: string,
  theme: Theme,
): Promise<void> {
  const fixture = createRelocatedE2eProject("sharecut-e2e-unsure-jump-");
  try {
    seedUnsureWords(fixture.projectPath);
    await switchE2eProject(fixture.projectPath);
    await checkUnsureWordJumpsInProject(page, fixture.projectPath, name, theme);
  } finally {
    try {
      await switchE2eProject(e2eProjectPath);
    } finally {
      removeRelocatedE2eProject(fixture.workspaceDir);
    }
  }
}

async function checkUnsureWordJumpsInProject(
  page: Page,
  projectPath: string,
  name: string,
  theme: Theme,
): Promise<void> {
  await openProject(page, projectPath);
  await setTheme(page, theme);
  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    /aligned dialogue/i,
  );
  await openPanel(page, "transcript");
  const next = page.getByRole("button", {
    name: "3 unsure words, go to the next",
  });
  await expect(next).toBeVisible();
  const selected = page.locator(
    ".sys-script-body .sys-script-word[data-selected]",
  );
  const stops: [string, string][] = [
    ["reference::3", "delighted"],
    ["reference::24", "delighted"],
    ["guest::12", "antonia"],
    ["reference::3", "delighted"],
  ];
  let last: Awaited<ReturnType<typeof recordPlacement>> | null = null;
  for (const [index, [key, word]] of stops.entries()) {
    await next.click();
    await expect(selected).toHaveCount(1);
    await expect(selected).toHaveAttribute("data-word-key", key);
    await expect(selected).toContainText(word);
    await expect(selected).toBeInViewport();
    last = await recordPlacement(page, `${name}-${index}`);
  }
  expect(last?.nextLine?.key).toBeTruthy();
  if (!last?.nextLine?.key)
    throw new Error("The fixture has no subsequent Script line");
  const nextLine = page.locator(
    `.sys-script-word[data-word-key="${last.nextLine.key}"]`,
  );
  await nextLine.click({ modifiers: ["Shift"] });
  await expect(nextLine).toHaveAttribute("data-selected");
  await expectPageAxeClean(page);
}
