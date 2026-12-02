import { expect, test } from "@playwright/test";
import {
  historyHead,
  postDocumentCommand,
  postHistoryMove,
} from "./documentCommand";
import {
  checkMixGeometry,
  checkNativeMixEdits,
  LONG_MIX_NAME,
  openPhoneMix,
  SHORT_MIX_NAME,
  savedMix,
} from "./phoneMix";
import { withShareableProject } from "./shareableProject";
import { createReviewShare } from "./shareNavigation";
import {
  openProject,
  openProjectDialog,
  runPaletteCommand,
  stageTab,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";

for (const { cell: viewport, theme } of withAppearance([
  { width: 320, height: 640 },
  { width: 360, height: 740 },
  { width: 360, height: 900 },
])) {
  test(`phone Mix fits ${viewport.width}x${viewport.height} in ${theme}`, async ({
    page,
  }, info) => {
    await page.setViewportSize(viewport);
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await expect(page.locator(".stage-frame--phone")).toBeVisible();
      for (let i = 0; i < 8; i++)
        await postDocumentCommand(
          page,
          "mix-geometry",
          "AddTrack",
          { label: `Extra voice ${i + 1} with a long recording name` },
          projectPath,
        );
      for (const label of [LONG_MIX_NAME, SHORT_MIX_NAME])
        await postDocumentCommand(
          page,
          "mix-geometry",
          "AddTrack",
          { label },
          projectPath,
        );
      await page.evaluate((theme) => {
        localStorage.setItem("daw_theme", theme);
        document.documentElement.setAttribute("data-theme", theme);
      }, theme);
      await openPhoneMix(page);
      await checkMixGeometry(page, info, { suite: "main" });
      await page
        .getByRole("dialog", { name: "Mix", exact: true })
        .getByRole("button", { name: "Close" })
        .click();
      await expect(
        page.getByRole("button", { name: "Mix", exact: true }),
      ).toBeFocused();
      await openPhoneMix(page);
      await page.keyboard.press("Escape");
      await expect(
        page.getByRole("button", { name: "Mix", exact: true }),
      ).toBeFocused();
    });
  });
}
test("phone Mix persists native edits, keeps S private and undoes saved changes", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await checkNativeMixEdits(page, projectPath);
  });
});
for (const { cell: viewport, theme, reducedMotion } of withAppearance([
  { width: 360, height: 740 },
  { width: 390, height: 844 },
])) {
  test(`phone Mix restores the fader after Escape and after a rejected save in ${theme}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.emulateMedia({
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setTheme(page, theme);
      const mix = await openPhoneMix(page);
      const before = await savedMix(page, projectPath);
      const headBefore = await historyHead(page, projectPath);
      const fader = mix.getByRole("spinbutton", {
        name: `Volume ${before[0].label}`,
        exact: true,
      });
      const fillWidth = () =>
        fader
          .locator(".sys-scrub-fill")
          .evaluate((fill) => fill.getBoundingClientRect().width);
      const beforeFill = await fillWidth();
      const initialDb = String(before[0].db);
      const drag = async () => {
        const box = await fader.boundingBox();
        if (!box) throw new Error("Mix fader has no box");
        const x = box.x + box.width * 0.6;
        const y = box.y + box.height * 0.5;
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.mouse.move(x - 60, y, { steps: 8 });
        await expect(fader).not.toHaveAttribute("aria-valuenow", initialDb);
        await expect.poll(fillWidth).toBeLessThan(beforeFill);
      };

      let attempts = 0;
      let releaseRefusal!: () => void;
      const release = new Promise<void>((resolve) => {
        releaseRefusal = resolve;
      });
      await page.route("**/api/document/command?*", async (route) => {
        if (
          route.request().postDataJSON()?.type !== "SetTrackFader" ||
          ++attempts !== 1
        ) {
          await route.continue();
          return;
        }
        await release;
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          json: { detail: "Rejected Mix fader save" },
        });
      });
      const refused = page.waitForResponse(
        (response) =>
          response.status() === 409 &&
          new URL(response.url()).pathname === "/api/document/command" &&
          response.request().postDataJSON()?.type === "SetTrackFader",
      );
      try {
        await drag();
        await page.keyboard.press("Escape");
        await expect(fader).toHaveAttribute("aria-valuenow", initialDb);
        await expect.poll(fillWidth).toBeCloseTo(beforeFill, 1);
        await page.mouse.up();
        expect(attempts).toBe(0);
        expect(await savedMix(page, projectPath)).toEqual(before);
        expect(await historyHead(page, projectPath)).toBe(headBefore);

        await drag();
        expect(await savedMix(page, projectPath)).toEqual(before);
        await page.mouse.up();
        await expect.poll(() => attempts).toBe(1);
        await expect(fader).not.toHaveAttribute("aria-valuenow", initialDb);
      } finally {
        releaseRefusal();
      }

      await refused;
      await expect(fader).toHaveAttribute("aria-valuenow", initialDb);
      await expect.poll(fillWidth).toBeCloseTo(beforeFill, 1);
      expect(await savedMix(page, projectPath)).toEqual(before);
      expect(await historyHead(page, projectPath)).toBe(headBefore);

      await drag();
      await page.mouse.up();
      await expect
        .poll(async () => {
          const db = (await savedMix(page, projectPath))[0].db;
          return (
            db < before[0].db &&
            String(db) === (await fader.getAttribute("aria-valuenow"))
          );
        })
        .toBe(true);
      expect(attempts).toBe(2);
      expect(await historyHead(page, projectPath)).not.toBe(headBefore);
      await postHistoryMove(
        page,
        "mix-refusal-undo",
        "UndoHistory",
        projectPath,
      );
      await expect(fader).toHaveAttribute("aria-valuenow", initialDb);
      expect(await savedMix(page, projectPath)).toEqual(before);
    });
  });
}

/** A Viewer link opens Review only, so there is no Mix sheet: it neither changes the saved mix nor gets a way to. */
test("viewer link has no Mix sheet and cannot override saved mute", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    const token = await createReviewShare(page, projectPath);
    const before = await savedMix(page, projectPath);
    await postDocumentCommand(
      page,
      "mix-readonly",
      "SetTrackMute",
      { track_id: before[1].id, muted: true },
      projectPath,
    );
    const persisted = await savedMix(page, projectPath);
    expect(persisted[1].muted).toBe(true);

    const posted: string[] = [];
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        /\/document\/command/.test(request.url())
      )
        posted.push(request.url());
    });
    await page.goto(`/r/${token}`);
    await expect(page.locator(".stage-frame--phone")).toBeVisible();
    await expect(page.getByRole("main", { name: "Review" })).toBeVisible();
    await expect(page.getByRole("tablist", { name: "Stages" })).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Mix", exact: true }),
    ).toHaveCount(0);

    // The palette lists Go to Edit, and the link refuses it.
    await openProjectDialog(page, "palette");
    const search = page.getByRole("combobox", { name: "Search commands" });
    await search.fill("Go to Edit");
    await search.press("Enter");
    await expect(page.getByRole("main", { name: "Review" })).toBeVisible();
    await expect(
      page.getByRole("dialog", { name: "Mix", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Mix", exact: true }),
    ).toHaveCount(0);

    expect(posted).toEqual([]);
    expect(await savedMix(page, projectPath)).toEqual(persisted);
  });
});

test("editor Mix commits saved volume through guest capabilities", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    const token = await createReviewShare(page, projectPath, "editor");
    const before = await savedMix(page, projectPath);
    await page.goto(`/r/${token}`);
    await page.getByRole("button", { name: "Dismiss hint" }).click();
    await expect(page.getByRole("note")).toHaveCount(0);
    const mix = await openPhoneMix(page);
    const slider = mix.getByRole("spinbutton", {
      name: `Volume ${before[0].label}`,
      exact: true,
    });
    await expect(slider).not.toHaveAttribute("aria-readonly", "true");
    await slider.focus();
    await slider.press("ArrowRight");
    await expect
      .poll(async () => (await savedMix(page, projectPath))[0].db)
      .toBe(before[0].db + 0.5);
    await mix
      .getByRole("button", { name: `Mute ${before[0].label}`, exact: true })
      .click();
    await expect
      .poll(async () => (await savedMix(page, projectPath))[0].muted)
      .toBe(!before[0].muted);
  });
});

test("phone Mix restores Escape focus after Tab and exports the full mix through the palette once closed", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await openPhoneMix(page);
    for (let step = 0; step < 4; step += 1) {
      await page.keyboard.press("Shift+Tab");
    }
    await expect(
      page
        .getByRole("tablist", { name: "Stages" })
        .getByRole("tab", { name: /^Edit\b/ }),
    ).toBeFocused();
    await expect(
      page.getByRole("dialog", { name: "Mix", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Mix", exact: true }),
    ).toBeFocused();
    await openPhoneMix(page);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await runPaletteCommand(page, "Export full mix");
    await expect(page.locator(".ui-toast-region--app .ui-toast")).toContainText(
      "Exported the full mix as WAV",
      { timeout: 60_000 },
    );
    await expect(stageTab(page, "edit")).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});
