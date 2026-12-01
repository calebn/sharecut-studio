import { expect, test } from "@playwright/test";
import { postDocumentCommand } from "./documentCommand";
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
import { withAppearance } from "./theme";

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
