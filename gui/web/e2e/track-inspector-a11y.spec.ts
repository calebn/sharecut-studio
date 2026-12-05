import fs from "node:fs";
import { expect, type Request, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import {
  emptyEnvelopeProject,
  envelopeTrack,
} from "./envelopeCreationEvidence";
import { openPhoneTimeline, rememberInspectorDetent } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openHostShare } from "./shareNavigation";
import { setTheme, withAppearance } from "./theme";
import {
  inspectTrack,
  trackHeaderButton,
  trackHeaderButtons,
} from "./trackHeader";

const SHELLS = [
  { shell: "phone", viewport: { width: 360, height: 800 } },
  { shell: "desktop", viewport: { width: 1440, height: 900 } },
] as const;

for (const { shell, viewport } of SHELLS) {
  for (const { cell: rootFont, theme, reducedMotion } of withAppearance([
    16, 32,
  ] as const)) {
    test.describe(`Track Inspector ${shell} root${rootFont} ${theme}`, () => {
      test.use({
        viewport,
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });

      test(`edits the track's name, kind and person and passes whole-sheet axe at root${rootFont}`, async ({
        page,
      }) => {
        await withShareableProject(
          async (projectPath) => {
            const track = envelopeTrack(projectPath);
            const metaWrites: string[] = [];
            const reorderWrites: string[] = [];
            page.on("request", (request: Request) => {
              if (
                request.method() === "POST" &&
                (request.postData() ?? "").includes("SetTrackMeta")
              )
                metaWrites.push(request.postData() ?? "");
              if (
                request.method() === "POST" &&
                (request.postData() ?? "").includes("ReorderTrack")
              )
                reorderWrites.push(request.postData() ?? "");
            });
            if (shell === "phone") await rememberInspectorDetent(page, "full");
            await openHostShare(page, projectPath);
            await openPhoneTimeline(page);
            await setTheme(page, theme);
            await page.locator("html").evaluate((html, px) => {
              html.style.fontSize = `${px}px`;
            }, rootFont);

            const header = trackHeaderButton(page, track.label);
            await expect(header).toBeVisible();
            await inspectTrack(page, header);

            const dialog = page.getByRole("dialog", {
              name: "Inspector",
              exact: true,
            });
            await expect(dialog).toBeVisible();
            await expect(page.locator(".sys-inspector")).toHaveCount(1);
            if (shell === "phone") {
              await expect(dialog).toHaveClass(/\bsys-inspector--phone\b/);
              await expect(dialog).toHaveAttribute("data-detent", "full");
            }

            const name = dialog
              .locator(".sys-inspector-header")
              .getByRole("textbox", { name: "Name", exact: true });
            await expect(name).toHaveValue(track.label);
            await expect(
              dialog.locator(".sys-inspector-header .sys-person-avatar"),
            ).toBeVisible();

            const kind = dialog.getByRole("group", {
              name: "Kind",
              exact: true,
            });
            await kind.scrollIntoViewIfNeeded();
            await expect(
              kind.getByRole("button", { name: "Voice", exact: true }),
            ).toHaveAttribute("aria-pressed", "true");
            for (const label of ["Speaker", "Role"])
              await expect(
                dialog.getByLabel(label, { exact: true }),
              ).toHaveCount(0);

            const people = dialog.getByRole("radiogroup", {
              name: "Person",
              exact: true,
            });
            await people.scrollIntoViewIfNeeded();
            const current = people.getByRole("radio", { name: /reference/ });
            await expect(current).toHaveAttribute("aria-checked", "true");
            await expect(current).toBeFocused();
            const laneOrder = () => trackHeaderButtons(page).allTextContents();
            const lanesBefore = await laneOrder();
            await page.keyboard.press("ArrowDown");
            await expect(
              people.getByRole("radio", { name: /guest/ }),
            ).toBeFocused();
            await page.keyboard.press("ArrowUp");
            await expect(current).toBeFocused();
            await page.keyboard.press("ArrowDown");
            expect(await laneOrder()).toEqual(lanesBefore);
            expect(reorderWrites).toEqual([]);
            await expect(current).toHaveAttribute("aria-checked", "true");
            expect(metaWrites).toEqual([]);
            await expectPageAxeClean(page, ".sys-inspector");

            await name.fill("Narrator");
            await name.press("Enter");
            await expect(trackHeaderButton(page, "Narrator")).toBeVisible();
            await expect(name).toHaveValue("Narrator");

            await dialog.getByRole("button", { name: "Add person" }).click();
            const field = dialog.getByRole("textbox", {
              name: "Name of the new person",
            });
            await field.fill("Priya");
            await field.press("Enter");
            const priya = people.getByRole("radio", { name: /Priya/ });
            await expect(priya).toHaveAttribute("aria-checked", "true");
            await expectPageAxeClean(page, ".sys-inspector");

            await page.keyboard.press("ControlOrMeta+z");
            await expect(priya).toHaveCount(0);
            await expect(
              people.getByRole("radio", { name: /reference/ }),
            ).toHaveAttribute("aria-checked", "true");
            await expect(trackHeaderButton(page, "Narrator")).toBeVisible();
          },
          undefined,
          emptyEnvelopeProject,
        );
      });
    });
  }
}

test("a focused Timeline track header reorders tracks with Shift+Arrow", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openHostShare(page, projectPath);
      await openPhoneTimeline(page);

      const headers = trackHeaderButtons(page);
      await expect(headers).toHaveCount(2);
      const first = envelopeTrack(projectPath).label;
      const header = trackHeaderButton(page, first);
      await expect(headers.first()).toHaveAccessibleName(first);

      await header.focus();
      await expect(header).toBeFocused();
      await page.keyboard.press("Shift+ArrowDown");
      await expect(headers.last()).toHaveAccessibleName(first);
      await expect(header).toBeFocused();

      await page.keyboard.press("Shift+ArrowUp");
      await expect(headers.first()).toHaveAccessibleName(first);
      await expect(header).toBeFocused();
    },
    undefined,
    emptyEnvelopeProject,
  );
});

for (const viewport of [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
  { width: 320, height: 568 },
]) {
  test.describe(`track effect save at ${viewport.width}`, () => {
    test.use({ viewport, hasTouch: viewport.width < 500 });
    test("explains disabled effects while saving, then clears", async ({
      page,
    }) => {
      let finishSave!: () => void;
      const saving = new Promise<void>((resolve) => {
        finishSave = resolve;
      });
      let requests = 0;
      await withShareableProject(
        async (projectPath) => {
          const track = envelopeTrack(projectPath);
          if (viewport.width < 500) await rememberInspectorDetent(page, "full");
          await openHostShare(page, projectPath);
          await openPhoneTimeline(page);
          if (viewport.width === 320) await setRootFontSize(page, 32);
          await inspectTrack(page, trackHeaderButton(page, track.label));
          const dialog = page.getByRole("dialog", {
            name: "Inspector",
            exact: true,
          });
          const compressor = dialog.getByRole("switch", {
            name: "acompressor",
            exact: true,
          });
          const deesser = dialog.getByRole("switch", {
            name: "deesser",
            exact: true,
          });
          await expect(compressor).toBeChecked();
          await expect(deesser).toBeChecked();
          await page.route("**/api/document/command**", async (route) => {
            if (route.request().postData()?.includes("SetEffectBypass")) {
              requests += 1;
              await saving;
            }
            await route.continue();
          });
          try {
            const chosen =
              viewport.width === 320
                ? dialog.getByRole("switch", { name: "equalizer", exact: true })
                : compressor;
            if (viewport.width < 500) await chosen.tap();
            else await chosen.click();
            for (const effect of await dialog.getByRole("switch").all()) {
              await expect(effect).toBeDisabled();
              await expect(effect).toHaveAccessibleDescription(
                "Wait for the current action to finish.",
              );
            }
            await expect.poll(() => requests).toBe(1);
            const localNote = dialog.getByText(
              "Wait for the current action to finish.",
              {
                exact: true,
              },
            );
            await expect(localNote).toBeVisible();
            await expect(localNote).toBeInViewport({ ratio: 1 });
            await expectPageAxeClean(page, ".sys-inspector");
            await expect(
              dialog
                .getByRole("status")
                .filter({ hasText: "Wait for the current action to finish." }),
            ).toHaveCount(1);
          } finally {
            finishSave();
          }
          await expect(compressor).toBeEnabled();
          await expect(deesser).toBeEnabled();
          if (viewport.width === 320)
            await expect(
              dialog.getByRole("switch", { name: "equalizer", exact: true }),
            ).not.toBeChecked();
          else await expect(compressor).not.toBeChecked();
          await expect(deesser).toBeChecked();
          await expect(compressor).toHaveAccessibleDescription("");
          await expect(deesser).toHaveAccessibleDescription("");
          await expect(
            dialog.getByText("Wait for the current action to finish.", {
              exact: true,
            }),
          ).toHaveCount(0);
          expect(requests).toBe(1);
        },
        undefined,
        (prefix) => {
          const fixture = emptyEnvelopeProject(prefix);
          const project = JSON.parse(
            fs.readFileSync(fixture.projectPath, "utf8"),
          );
          project.mix.processing_chains = [
            {
              track_id: project.timeline.tracks[0].id,
              effects: [
                { effect: "acompressor", params: {} },
                { effect: "deesser", params: {} },
                { effect: "highpass", params: {} },
                { effect: "loudnorm", params: {} },
                { effect: "equalizer", params: {} },
              ],
            },
          ];
          fs.writeFileSync(fixture.projectPath, JSON.stringify(project));
          return fixture;
        },
      );
    });
  });
}
