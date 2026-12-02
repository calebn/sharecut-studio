import { expect, type Page, type TestInfo } from "@playwright/test";
import type { ProjectView } from "../src/types/project";
import { isApplePlatform } from "../src/utils/platform";
import { expectPageAxeClean } from "./axe";
import { phone } from "./stageNav";
import { ownsStudioAxe, type StudioAxeOwnership } from "./studioAxeOwnership";

export const LONG_MIX_NAME =
  "Mira voice recorded at the studio, interview take 2 with the whole panel";
export const SHORT_MIX_NAME = "Short voice";

export async function openPhoneMix(page: Page) {
  const mix = await phone.openMix(page);
  await expect(page.getByRole("dialog")).toHaveCount(1);
  await expect(mix.getByRole("button", { name: "Close" })).toBeFocused();
  await mix.evaluate(async (el) => {
    await Promise.all(
      el.getAnimations().map((animation) => animation.finished),
    );
  });
  return mix;
}

export async function savedMix(page: Page, projectPath: string) {
  const response = await page.request.get(
    `/api/project?phase=full&path=${encodeURIComponent(projectPath)}`,
  );
  expect(response.ok()).toBe(true);
  const snapshot = (await response.json()) as ProjectView;
  return snapshot.tracks.map((track) => ({
    id: track.id,
    label: track.label || track.id,
    db: track.fader_db ?? 0,
    muted: Boolean(track.muted),
  }));
}

export async function checkMixGeometry(
  page: Page,
  info: TestInfo,
  owner: StudioAxeOwnership,
) {
  const mix = page.getByRole("dialog", { name: "Mix", exact: true });
  const geometry = await mix.evaluate(
    (el, names) => {
      const rect = el.getBoundingClientRect();
      const nav = document
        .querySelector(".stage-frame-tabs")
        ?.getBoundingClientRect();
      const rowElements = [...el.querySelectorAll(".track-mix-row")];
      const rows = rowElements.map((row) => row.getBoundingClientRect().height);
      const rowFor = (name: string) =>
        rowElements.find(
          (row) => row.querySelector(".track-mix-name")?.textContent === name,
        );
      const rowHeight = (name: string) =>
        rowFor(name)?.getBoundingClientRect().height;
      const rowLayouts = rowElements.map((row) => {
        const firstButton = row
          .querySelector(".trk-btn")
          ?.getBoundingClientRect();
        return {
          nameBottom: row
            .querySelector(".track-mix-name")
            ?.getBoundingClientRect().bottom,
          firstButtonTop: firstButton?.top,
          muteLeft: firstButton?.left,
        };
      });
      const longName = rowFor(names.long)?.querySelector(".track-mix-name");
      const targets = [
        ...el.querySelectorAll(
          ".track-mix button,.track-mix input,.dialog-close",
        ),
      ].map((control) => {
        const box = control.getBoundingClientRect();
        return { width: box.width, height: box.height };
      });
      return {
        sheetBottom: rect.bottom,
        navTop: nav?.top,
        viewportWidth: innerWidth,
        documentWidth: document.documentElement.scrollWidth,
        mixWidth: el.clientWidth,
        mixScrollWidth: el.scrollWidth,
        rows,
        rowLayouts,
        rootFontSize: parseFloat(
          getComputedStyle(document.documentElement).fontSize,
        ),
        rowWidth: rowElements[0]?.getBoundingClientRect().width,
        longNameScrollHeight: longName?.scrollHeight,
        longNameClientHeight: longName?.clientHeight,
        longNameHeight: rowHeight(names.long),
        shortNameHeight: rowHeight(names.short),
        targets,
      };
    },
    { long: LONG_MIX_NAME, short: SHORT_MIX_NAME },
  );
  expect(geometry.documentWidth).toBeLessThanOrEqual(geometry.viewportWidth);
  expect(geometry.mixScrollWidth).toBeLessThanOrEqual(geometry.mixWidth);
  expect(geometry.sheetBottom).toBeLessThanOrEqual((geometry.navTop ?? 0) + 1);
  expect(geometry.rows.every((height) => height >= 56)).toBe(true);
  expect(geometry.longNameHeight).toBeDefined();
  const nameGrowth = geometry.longNameHeight! - geometry.shortNameHeight!;
  expect(nameGrowth).toBeGreaterThanOrEqual(0);
  expect(nameGrowth).toBeLessThan(60);
  const stackedMaxRem = 28;
  const isStacked = geometry.rowWidth! / geometry.rootFontSize <= stackedMaxRem;
  if (isStacked) {
    for (const layout of geometry.rowLayouts) {
      expect(layout.nameBottom!).toBeLessThanOrEqual(
        layout.firstButtonTop! + 1,
      );
    }
    const muteLefts = geometry.rowLayouts.map((layout) => layout.muteLeft!);
    expect(Math.max(...muteLefts) - Math.min(...muteLefts)).toBeLessThanOrEqual(
      1,
    );
    expect(geometry.longNameScrollHeight!).toBeLessThanOrEqual(
      geometry.longNameClientHeight! + 1,
    );
  }
  for (const target of geometry.targets) {
    expect(target.width).toBeGreaterThanOrEqual(44);
    expect(target.height).toBeGreaterThanOrEqual(44);
  }
  const last = mix.getByRole("listitem").last();
  await last.scrollIntoViewIfNeeded();
  const body = await page.locator(".bottom-sheet-body").boundingBox();
  const row = await last.boundingBox();
  expect(row!.y + row!.height).toBeLessThanOrEqual(body!.y + body!.height + 1);
  if (ownsStudioAxe(owner)) {
    await expectPageAxeClean(page);
  }
  await info.attach("mix-geometry", {
    body: JSON.stringify(geometry),
    contentType: "application/json",
  });
  await page.screenshot({ path: info.outputPath("mix.png") });
}

export async function checkNativeMixEdits(page: Page, projectPath: string) {
  const mix = await openPhoneMix(page);
  const before = await savedMix(page, projectPath);
  const first = before[0];
  const slider = mix.getByRole("spinbutton", {
    name: `Volume ${first.label}`,
    exact: true,
  });
  const expectedKeyboardDb = Math.min(12, first.db + 0.5);
  await slider.focus();
  await slider.press("ArrowRight");
  await expect(slider).toHaveAttribute(
    "aria-valuenow",
    String(expectedKeyboardDb),
  );
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].db)
    .toBe(expectedKeyboardDb);
  const box = await slider.boundingBox();
  const grabX = box!.x + box!.width * 0.6;
  const grabY = box!.y + box!.height * 0.5;
  await page.mouse.move(grabX, grabY);
  await page.mouse.down();
  await page.mouse.move(grabX - 60, grabY, { steps: 8 });
  // A drag only previews; the save lands on release.
  expect((await savedMix(page, projectPath))[0].db).toBe(expectedKeyboardDb);
  await page.mouse.up();
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].db)
    .toBeLessThan(expectedKeyboardDb);
  const draft = (await savedMix(page, projectPath))[0].db;
  await mix
    .getByRole("button", { name: `Mute ${first.label}`, exact: true })
    .click();
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].muted)
    .toBe(!first.muted);
  const saved = await savedMix(page, projectPath);
  await mix
    .getByRole("button", { name: `Solo ${first.label}`, exact: true })
    .click();
  await expect(
    mix.getByRole("button", { name: `Solo ${first.label}`, exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(await savedMix(page, projectPath)).toEqual(saved);
  await page.reload();
  await expect(page.locator(".stage-frame--phone")).toBeVisible();
  await expect(
    page.getByRole("dialog", { name: "Mix", exact: true }),
  ).toHaveCount(0);
  const reloaded = await openPhoneMix(page);
  await expect(
    reloaded.getByRole("spinbutton", {
      name: `Volume ${first.label}`,
      exact: true,
    }),
  ).toHaveAttribute("aria-valuenow", String(draft));
  await expect(
    reloaded.getByRole("button", { name: `Mute ${first.label}`, exact: true }),
  ).toHaveAttribute("data-mute-state", "saved");
  await reloaded.getByRole("button", { name: "Close" }).click();
  await expect(
    page.getByRole("button", { name: "Mix", exact: true }),
  ).toBeFocused();
  const undo = (await page.evaluate(isApplePlatform)) ? "Meta+z" : "Control+z";
  await page.keyboard.press(undo);
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].muted)
    .toBe(first.muted);
  await page.keyboard.press(undo);
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].db)
    .toBe(expectedKeyboardDb);
  await page.keyboard.press(undo);
  await expect
    .poll(async () => (await savedMix(page, projectPath))[0].db)
    .toBe(first.db);

  const reopened = await openPhoneMix(page);
  const volume = reopened.getByRole("spinbutton", {
    name: `Volume ${first.label}`,
    exact: true,
  });
  await expect(volume).toHaveAttribute("aria-valuenow", String(first.db));
  await volume.focus();
  const cancelBox = (await volume.boundingBox())!;
  const x = cancelBox.x + cancelBox.width * 0.6;
  const y = cancelBox.y + cancelBox.height * 0.5;
  let gainWrites = 0;
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname === "/api/document/command" &&
      request.postDataJSON()?.type === "SetTrackFader"
    ) {
      gainWrites += 1;
    }
  });
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x - 60, y, { steps: 8 });
  await expect(volume).not.toHaveAttribute("aria-valuenow", String(first.db));
  expect((await savedMix(page, projectPath))[0].db).toBe(first.db);
  await page.keyboard.press("Escape");
  await expect(volume).toHaveAttribute("aria-valuenow", String(first.db));
  await page.mouse.up();
  expect((await savedMix(page, projectPath))[0].db).toBe(first.db);
  expect(gainWrites).toBe(0);
  // Regrab right after Escape on the same open sheet (#1034): a smoke check in
  // a real browser. It does not fail if cancelDrag forgets to reset its drag
  // (the mouse-up above clears it); ScrubField.test.tsx is the guard for that.
  await page.mouse.move(x, y);
  await page.mouse.down();
  for (let step = 1; step <= 8; step += 1) {
    await page.mouse.move(x - 8 * step, y);
  }
  await expect(volume).not.toHaveAttribute("aria-valuenow", String(first.db));
  expect((await savedMix(page, projectPath))[0].db).toBe(first.db);
  await page.mouse.up();
  await expect
    .poll(async () => {
      const saved = (await savedMix(page, projectPath))[0].db;
      const shown = Number(await volume.getAttribute("aria-valuenow"));
      return saved < first.db && saved === shown;
    })
    .toBe(true);
  expect(gainWrites).toBe(1);
  await reopened.getByRole("button", { name: "Close" }).click();
}
