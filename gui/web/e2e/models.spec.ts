import { expect, test } from "@playwright/test";
import { expectReadingSurfaceAxeClean, expectSurfaceAxeClean } from "./axe";
import { chooseHomeMenuItem, openHome } from "./home";
import {
  expectNoHorizontalScroll,
  expectTouchTargets,
  mockBootstrap,
  prepare,
  ROWS,
  row,
  runningJob,
  shot,
  THEMES,
  VIEWPORTS,
} from "./modelsMock";
import { openHostProject } from "./overlayReachability";

for (const viewport of VIEWPORTS) {
  for (const theme of THEMES) {
    test.describe(`models ${viewport.name} ${theme}`, () => {
      test.use({
        viewport: { width: viewport.width, height: viewport.height },
      });

      test("Home offers one Setup card for the bundle, with the full list behind Choose, and downloads nothing", async ({
        page,
      }) => {
        await prepare(page, theme, false);
        const mock = await mockBootstrap(page);
        await page.route(
          (url) => url.pathname === "/api/projects/recent",
          (route) => route.fulfill({ json: { projects: [] } }),
        );
        await openHome(page, { dismissSetup: false });
        const setup = page.getByRole("region", { name: "Get ShareCut ready" });
        await expect(setup).toBeVisible();
        await expect(
          setup.getByText(/One download, about 2 GB\./),
        ).toBeVisible();
        await expect(
          setup.getByRole("button", { name: "Get ready" }),
        ).toBeEnabled();
        await expect(
          setup.getByRole("button", { name: "Get ready" }),
        ).not.toHaveClass(/\bprimary\b/);
        const importTile = page.locator(".sys-home .sys-start--import");
        await expect(importTile).toBeEnabled();
        await expect(importTile).toHaveClass(/sys-start--primary/);
        await expect(page.locator(".sys-need")).toHaveCount(0);
        await setup.getByRole("button", { name: "Choose…" }).click();
        const dialog = page.getByRole("dialog", { name: "Models" });
        await expect(dialog).toBeVisible();
        await expect(
          dialog
            .locator(".sys-need-name")
            .evaluateAll((els) => els.map((el) => el.textContent)),
        ).resolves.toEqual([
          "Transcription",
          "Word timing",
          "Speaker split",
          "Noise reduction",
        ]);
        await expect(
          dialog
            .getByRole("group", { name: "Size" })
            .getByRole("button", { name: /^Best/ }),
        ).toHaveAttribute("aria-pressed", "true");
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(dialog);
        await expectReadingSurfaceAxeClean(page);
        await shot(page, viewport.name, theme, "setup-choose", true);
        expect(mock.runs).toEqual([]);
      });

      test("Get ready starts one download for the bundle and the card shows its live bar", async ({
        page,
      }) => {
        await prepare(page, theme, false);
        const mock = await mockBootstrap(page);
        await openHome(page, { dismissSetup: false });
        const setup = page.getByRole("region", {
          name: /ShareCut ready/,
        });
        await setup.getByRole("button", { name: "Get ready" }).click();
        await expect.poll(() => mock.runs.length).toBe(1);
        expect(mock.runs[0]).toMatchObject({
          components: ["whisper", "rnnoise", "word-aligner", "speaker-ecapa"],
        });
        await expect(
          page.getByRole("region", { name: "Getting ShareCut ready" }),
        ).toBeVisible();
        await expect(setup.getByText("420 MB of 2.0 GB")).toBeVisible();
        await expect(
          setup.getByRole("button", { name: "Cancel" }),
        ).toBeEnabled();
        await expectNoHorizontalScroll(page);
        await expectReadingSurfaceAxeClean(page);
        await shot(page, viewport.name, theme, "setup-downloading", true);
      });

      test("a pinned-model failure gives the Setup card and Models sheet an in-app retry", async ({
        page,
      }) => {
        await prepare(page, theme, false);
        const failure = {
          kind: "pin_mismatch",
          status: null,
          plain:
            "Unexpected model version. Run: podcast bootstrap --component whisper --upgrade",
        };
        const mock = await mockBootstrap(page, {
          events: () =>
            `retry: 3600000\n\ndata: ${JSON.stringify({
              job: {
                id: "job-1",
                kind: "bootstrap",
                failed_components: ["whisper"],
                components: ["whisper"],
                whisper_model: "large-v3-turbo",
                status: "error",
                error: failure.plain,
                failure,
                result: {
                  results: {
                    whisper: { ok: false, error: failure.plain, failure },
                  },
                },
              },
            })}\n\n`,
        });
        await openHome(page, { dismissSetup: false });
        const setup = page.getByRole("region", { name: "Get ShareCut ready" });
        await setup.getByRole("button", { name: "Get ready" }).click();
        await expect.poll(() => mock.runs.length).toBe(1);
        await expect(
          setup.getByText("The download didn't finish."),
        ).toBeVisible();
        const guidance = "The downloaded model is not the expected version.";
        await expect(setup.getByText(guidance)).toBeVisible();
        await expect(setup).not.toContainText("podcast bootstrap");
        await expect(
          setup.getByRole("button", { name: "Try again" }),
        ).toBeEnabled();
        await expectNoHorizontalScroll(page);
        await expectReadingSurfaceAxeClean(page);
        await shot(page, viewport.name, theme, "setup-failed", true);
        await setup.getByRole("button", { name: "Choose…" }).click();
        const dialog = page.getByRole("dialog", { name: "Models" });
        await expect(dialog).toBeVisible();
        await expect(row(dialog, "Transcription")).toContainText(guidance);
        await expect(dialog).not.toContainText("podcast bootstrap");
        await expect(
          row(dialog, "Transcription").getByRole("button", {
            name: "Try again Transcription",
          }),
        ).toBeEnabled();
      });

      test("Models opens from Home with the skip flag and shows every state", async ({
        page,
      }) => {
        await prepare(page, theme, true);
        const rows = ROWS.map((r) => ({ ...r }));
        rows[0]!.state = "installed";
        rows[1]!.state = "update_needed";
        const failure = {
          kind: "http",
          status: 404,
          plain: "The download server doesn't have the speaker model.",
        };
        const mock = await mockBootstrap(page, {
          rows,
          events: () =>
            `retry: 3600000\n\ndata: ${JSON.stringify({
              job: {
                id: "job-1",
                kind: "bootstrap",
                failed_components: ["speaker-ecapa"],
                components: ["speaker-ecapa"],
                whisper_model: "large-v3-turbo",
                status: "error",
                error: failure.plain,
                failure,
                result: {
                  results: {
                    "speaker-ecapa": {
                      ok: false,
                      error: failure.plain,
                      failure,
                    },
                  },
                },
              },
            })}\n\n`,
        });
        await openHome(page, { dismissSetup: false });
        await expect(
          page.getByRole("region", { name: "Get ShareCut ready" }),
        ).toHaveCount(0);
        await chooseHomeMenuItem(page, "Settings");
        await page
          .getByRole("dialog", { name: "Settings" })
          .getByRole("button", { name: "Models" })
          .click();
        const dialog = page.getByRole("dialog", { name: "Models" });
        await expect(dialog).toBeVisible();
        await expect(row(dialog, "Transcription")).toContainText(
          "Installed · 1.6 GB",
        );
        await expect(row(dialog, "Noise reduction")).toContainText(
          "Update available",
        );
        await expect(
          row(dialog, "Noise reduction").getByRole("button", {
            name: "Update Noise reduction",
          }),
        ).toHaveCount(0);
        await row(dialog, "Noise reduction")
          .getByRole("button", { name: "More for Noise reduction" })
          .click();
        await expect(
          page.getByRole("menuitem", { name: "Update Noise reduction" }),
        ).toBeEnabled();
        await page.keyboard.press("Escape");
        await expect(row(dialog, "Word timing")).toContainText(
          "Not installed · 360 MB",
        );
        await row(dialog, "Speaker split")
          .getByRole("button", { name: "Get Speaker split" })
          .click();
        const failed = row(dialog, "Speaker split");
        await expect(failed).toContainText(failure.plain);
        await expect(
          failed.getByRole("button", { name: "Try again Speaker split" }),
        ).toBeEnabled();
        expect(mock.runs).toHaveLength(1);
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(dialog);
        await expectReadingSurfaceAxeClean(page);
        await shot(page, viewport.name, theme, "dialog-states");
        await page.keyboard.press("Escape");
        await expect(dialog).toBeHidden();
      });

      test("a 409 on Download adopts the running job and disables the other buttons with a reason", async ({
        page,
      }) => {
        await prepare(page, theme, true);
        const mock = await mockBootstrap(page, {
          runResponse: (_body, m) => {
            m.job = runningJob(["whisper"]);
            return {
              status: 409,
              headers: { "X-Sharecut-Error-Code": "bootstrap_job_running" },
              body: {
                detail: "Another download is already running (whisper)",
                running: ["whisper"],
                cancelling: false,
              },
            };
          },
        });
        await openHome(page, { dismissSetup: false });
        await chooseHomeMenuItem(page, "Settings");
        await page
          .getByRole("dialog", { name: "Settings" })
          .getByRole("button", { name: "Models" })
          .click();
        const dialog = page.getByRole("dialog", { name: "Models" });
        await expect(dialog).toBeVisible();

        // Short landscape: the sheet body scrolls and the first row's action stays reachable.
        const body = dialog
          .locator(".command-palette-body, .bottom-sheet-body")
          .first();
        const scrolls = await body.evaluate(
          (el) => el.scrollHeight > el.clientHeight,
        );
        if (viewport.height <= 400) {
          expect(scrolls, "the sheet body scrolls on a short screen").toBe(
            true,
          );
        }
        const whisperDownload = row(dialog, "Transcription").getByRole(
          "button",
          { name: "Get Transcription" },
        );
        await whisperDownload.scrollIntoViewIfNeeded();
        await expect(whisperDownload).toBeInViewport();

        await row(dialog, "Word timing")
          .getByRole("button", { name: "Get Word timing" })
          .click();
        await expect.poll(() => mock.runs.length).toBe(1);
        await expect(row(dialog, "Transcription")).toContainText(
          "420 MB of 1.6 GB",
        );
        for (const [label, name] of [
          ["Noise reduction", "Get Noise reduction"],
          ["Word timing", "Get Word timing"],
          ["Speaker split", "Get Speaker split"],
        ] as const) {
          const button = row(dialog, label).getByRole("button", { name });
          await expect(button).toBeDisabled();
          await expect(button).toHaveAccessibleDescription(
            "Another download is running",
          );
        }
        await expect(
          row(dialog, "Transcription").getByRole("button", {
            name: "Cancel Transcription download",
          }),
        ).toBeEnabled();
        expect(mock.runs).toHaveLength(1);
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(dialog);
        await expectReadingSurfaceAxeClean(page);
        await shot(page, viewport.name, theme, "dialog-busy-409");
      });
    });
  }
}

test.describe("models palette command 1440x900", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  for (const theme of THEMES) {
    test(`Manage models… opens the sheet from a project (${theme})`, async ({
      page,
    }) => {
      await prepare(page, theme, true);
      const mock = await mockBootstrap(page);
      await openHostProject(page);
      await page.keyboard.press("Shift+Slash");
      const search = page.getByRole("combobox", { name: "Search commands" });
      await expect(search).toBeVisible();
      await search.fill("Manage models");
      await expect(
        page.getByRole("option", { name: /Manage models…/ }),
      ).toBeVisible();
      await page.getByRole("option", { name: /Manage models…/ }).click();
      const dialog = page.getByRole("dialog", { name: "Models" });
      await expect(dialog).toBeVisible();
      await expect(dialog.locator(".sys-need")).toHaveCount(4);
      await expectSurfaceAxeClean(page, ".command-palette-panel");
      await shot(page, "1440x900", theme, "palette-opens-sheet");
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      expect(mock.runs).toEqual([]);
    });
  }
});

test.describe("models download progress on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("an unknown total has a visible marker without a numeric value", async ({
    page,
  }) => {
    const mock = await mockBootstrap(page, {
      job: {
        ...runningJob(["whisper", "word-aligner"]),
        download: { component: "whisper", bytes: 420_000_000, total: null },
      },
    });
    await openHome(page);
    await chooseHomeMenuItem(page, "Settings");
    await page
      .getByRole("dialog", { name: "Settings" })
      .getByRole("button", { name: "Models" })
      .click();
    const models = page.getByRole("dialog", { name: "Models" });
    const transcription = row(models, "Transcription");
    const bar = transcription.getByRole("progressbar", {
      name: "Getting Transcription",
    });
    await expect(bar).toBeVisible();
    await expect(bar).not.toHaveAttribute("aria-valuenow");
    await expect(bar).toHaveAttribute("aria-valuetext", "420 MB downloaded");
    const cancel = transcription.getByRole("button", {
      name: "Cancel Transcription download",
    });
    await expect(cancel).toBeEnabled();
    await expect(
      row(models, "Word timing").getByRole("progressbar"),
    ).toHaveCount(0);
    const readMarker = () =>
      bar.evaluate((track) => {
        const marker = getComputedStyle(track, "::after");
        return {
          content: marker.content,
          width: Number.parseFloat(marker.inlineSize),
          start: Number.parseFloat(marker.insetInlineStart),
          trackWidth: track.getBoundingClientRect().width,
          border: Number.parseFloat(marker.borderBlockEndWidth),
          borderColor: marker.borderBlockEndColor,
          background: marker.backgroundColor,
          trackColor: getComputedStyle(track).backgroundColor,
          animation: marker.animationName,
        };
      });
    const expectCenteredMarker = async () => {
      const marker = await readMarker();
      expect(marker.content).not.toBe("none");
      expect(marker.width).toBeGreaterThan(0);
      expect(marker.start).toBeGreaterThan(0);
      expect(marker.start + marker.width).toBeLessThan(marker.trackWidth);
      expect(marker.background).not.toBe(marker.trackColor);
      expect(marker.animation).toBe("none");
    };
    await page.emulateMedia({
      reducedMotion: "no-preference",
      forcedColors: "none",
    });
    await expectCenteredMarker();
    await page.emulateMedia({ reducedMotion: "reduce", forcedColors: "none" });
    await expectCenteredMarker();
    await page.emulateMedia({
      reducedMotion: "reduce",
      forcedColors: "active",
    });
    const forced = await readMarker();
    expect(forced.border).toBeGreaterThan(0);
    expect(forced.borderColor).not.toBe(forced.trackColor);
    const cancellation = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        new URL(request.url()).pathname === "/api/bootstrap/cancel",
    );
    await cancel.click();
    expect((await cancellation).postDataJSON()).toEqual({ job_id: "job-1" });
    expect(mock.runs).toEqual([]);
  });
});

test.describe("models sheet in a project on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("rises as a full-height bottom sheet with every row reachable", async ({
    page,
  }) => {
    await prepare(page, "light", true);
    const mock = await mockBootstrap(page);
    await openHostProject(page);
    await page.keyboard.press("Shift+Slash");
    await page
      .getByRole("combobox", { name: "Search commands" })
      .fill("Manage models");
    await page.getByRole("option", { name: /Manage models…/ }).click();
    const dialog = page.getByRole("dialog", { name: "Models" });
    await expect(dialog).toBeVisible();
    const panel = dialog;
    const slot = page.locator(".bottom-sheet-root");
    const bottomOf = async (target: typeof slot) => {
      const box = await target.boundingBox();
      return box && Math.round(box.y + box.height);
    };
    await expect
      .poll(async () => (await bottomOf(panel)) === (await bottomOf(slot)))
      .toBe(true);
    const last = row(dialog, "Noise reduction").getByRole("button", {
      name: "Get Noise reduction",
    });
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
    await expectNoHorizontalScroll(page);
    await expectSurfaceAxeClean(page, ".bottom-sheet");
    await shot(page, "390x844", "light", "palette-sheet");
    expect(mock.runs).toEqual([]);
  });
});
