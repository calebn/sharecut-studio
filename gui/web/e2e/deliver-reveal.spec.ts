import { mkdir, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectFitsViewport } from "./overlayReachability";
import { silenceWav, withShareableProject } from "./shareableProject";
import { deliverPage, openDeliverOutput, openProject } from "./stageNav";

test("desktop Deliver shows recovery when a listed file disappears before Reveal", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.assign(window, { isTauri: true });
  });
  await withShareableProject(async (projectPath) => {
    const filename = "aligned_dialogue.wav";
    const exportDir = path.join(path.dirname(projectPath), "export");
    const exportPath = path.join(exportDir, filename);
    await mkdir(exportDir, { recursive: true });
    await writeFile(exportPath, silenceWav());
    await openProject(page, projectPath, { stage: "deliver" });
    await openDeliverOutput(page, "Episode file");

    const reveal = deliverPage(page).getByRole("button", {
      name: `Reveal ${filename}`,
    });
    await expect(reveal).toBeVisible();
    await rm(exportPath);

    const refusal = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/export/files/reveal" &&
        response.request().method() === "POST",
    );
    await reveal.click();

    const response = await refusal;
    expect(response.request().postDataJSON()).toEqual({
      path: projectPath,
      id: filename,
    });
    expect(response.status()).toBe(404);
    expect(response.headers()["x-sharecut-error-code"]).toBe(
      "export_file_gone",
    );
    const errorToast = page.locator(".ui-toast--error");
    await expect(errorToast).toBeVisible();
    await expect(errorToast).toHaveText(
      /That export file is gone\. Export it again to show it in its folder\./,
    );
    await expect(
      page.locator('.stage-frame > .sr-only[role="status"]'),
    ).toHaveText(
      "That export file is gone. Export it again to show it in its folder.",
    );
  });
});

const VIEWPORTS = [
  { name: "desktop", width: 1280, height: 800 },
  { name: "phone", width: 390, height: 844 },
];

for (const viewport of VIEWPORTS) {
  test(`desktop Deliver names the export folder under the files at ${viewport.name} size`, async ({
    page,
  }, testInfo) => {
    await page.addInitScript(() => {
      Object.assign(window, { isTauri: true });
    });
    await page.setViewportSize(viewport);
    await withShareableProject(async (projectPath) => {
      const exportDir = path.join(path.dirname(projectPath), "export");
      await mkdir(exportDir, { recursive: true });
      await writeFile(
        path.join(exportDir, "aligned_dialogue.wav"),
        silenceWav(),
      );
      await openProject(page, projectPath, { stage: "deliver" });
      await openDeliverOutput(page, "Episode file");

      const deliver = deliverPage(page);
      await expect(
        deliver.getByRole("button", { name: "Reveal aligned_dialogue.wav" }),
      ).toBeVisible();
      const copy = deliver.getByRole("button", {
        name: "Save a copy of aligned_dialogue.wav",
      });
      await expect(copy).toBeVisible();
      await copy.scrollIntoViewIfNeeded();
      await expectFitsViewport(page, copy);
      const line = deliver.getByText(/^Saved in/);
      await expect(line).toHaveText(
        `Saved in ${path.basename(path.dirname(projectPath))}/export`,
      );
      await line.scrollIntoViewIfNeeded();
      await expectFitsViewport(page, line);
      await page.screenshot({
        path: testInfo.outputPath(`saved-in-desktop-app-${viewport.width}.png`),
      });
    });
  });

  test(`a browser names no folder at ${viewport.name} size`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize(viewport);
    await withShareableProject(async (projectPath) => {
      const exportDir = path.join(path.dirname(projectPath), "export");
      await mkdir(exportDir, { recursive: true });
      await writeFile(
        path.join(exportDir, "aligned_dialogue.wav"),
        silenceWav(),
      );
      await openProject(page, projectPath, { stage: "deliver" });
      await openDeliverOutput(page, "Episode file");

      const deliver = deliverPage(page);
      await expect(
        deliver.getByRole("link", { name: /^Download aligned_dialogue\.wav/ }),
      ).toBeVisible();
      await expect(
        deliver.getByRole("button", { name: /Save a copy/ }),
      ).toHaveCount(0);
      await expect(deliver.getByText(/Saved in/)).toHaveCount(0);
      await page.screenshot({
        path: testInfo.outputPath(`browser-no-folder-${viewport.width}.png`),
      });
    });
  });
}
