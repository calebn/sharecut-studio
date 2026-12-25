import fs from "node:fs";
import { expect, type Request, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import {
  emptyEnvelopeProject,
  envelopeTrack,
} from "./envelopeCreationEvidence";
import { controlGeometry, wheelInspector } from "./inspectorResponsiveEvidence";
import { openPhoneTimeline, rememberInspectorDetent } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openHostShare, openPreparedHostShare } from "./shareNavigation";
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
            const before = await controlGeometry(field);
            let release!: () => void;
            const holding = new Promise<void>((resolve) => {
              release = resolve;
            });
            let sent = 0;
            await page.route("**/api/document/command**", async (route) => {
              const command = route.request().postDataJSON();
              if (command?.type === "SetTrackMeta") {
                sent += 1;
                await holding;
              }
              await route.continue();
            });
            try {
              await field.press("Enter");
              await expect.poll(() => sent).toBe(1);
              await expect(field).toHaveJSProperty("readOnly", true);
              await expect(field).toBeFocused();
              await expect(field).toHaveAccessibleDescription(
                "Saving this change…",
              );
              const note = dialog.getByText("Saving this change…", {
                exact: true,
              });
              await expect(note).toHaveClass("sr-only");
              const geometry = await controlGeometry(field);
              for (const dimension of ["x", "y", "width", "height"] as const) {
                expect(geometry.rect[dimension]).toBeCloseTo(
                  before.rect[dimension],
                  0,
                );
              }
              expect(geometry.fullyVisible).toBe(before.fullyVisible);
              expect(geometry.hitsControl).toBe(before.hitsControl);
              await test.info().attach("add-person-held", {
                body: JSON.stringify({
                  before,
                  field: geometry,
                }),
                contentType: "application/json",
              });
              await expectPageAxeClean(page, ".sys-inspector");
              await field.press("Enter");
              expect(sent).toBe(1);
            } finally {
              release();
            }
            const priya = people.getByRole("radio", { name: /Priya/ });
            await expect(priya).toHaveAttribute("aria-checked", "true");
            await expect(field).toHaveCount(0);
            await page.unroute("**/api/document/command**");
            expect(sent).toBe(1);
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
          await openPreparedHostShare(page, projectPath);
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
            const localNote = dialog.locator(
              '[data-row="effect-wait"] .track-effect-wait',
            );
            await expect(localNote).toHaveText(
              "Wait for the current action to finish.",
            );
            const noteId = await localNote.getAttribute("id");
            expect(noteId).toBeTruthy();
            for (const effect of await dialog.getByRole("switch").all())
              await expect(effect).toHaveAttribute("aria-describedby", noteId!);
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

const META_WAIT = "Wait for the current action to finish.";

for (const { viewport, short } of [
  { viewport: { width: 1440, height: 900 }, short: false },
  { viewport: { width: 390, height: 844 }, short: false },
  { viewport: { width: 390, height: 844 }, short: true },
]) {
  test.describe(`Track metadata wait at ${short ? "320 large" : viewport.width}`, () => {
    test.use({
      viewport,
      hasTouch: viewport.width < 500,
      isMobile: viewport.width < 500,
      reducedMotion: "reduce",
    });
    for (const field of ["Kind", "Person"] as const) {
      test(`explains held ${field} and restores the controls`, async ({
        page,
      }, info) => {
        await withShareableProject(
          async (projectPath) => {
            const track = envelopeTrack(projectPath);
            if (viewport.width < 500)
              await rememberInspectorDetent(page, "full");
            await openPreparedHostShare(page, projectPath);
            await openPhoneTimeline(page);
            await inspectTrack(page, trackHeaderButton(page, track.label));
            const dialog = page.getByRole("dialog", {
              name: "Inspector",
              exact: true,
            });
            const kind = dialog.getByRole("group", {
              name: "Kind",
              exact: true,
            });
            const buttons = kind.getByRole("button");
            const people = dialog.getByRole("radiogroup", {
              name: "Person",
              exact: true,
            });
            const radios = people.getByRole("radio");
            const target =
              field === "Kind"
                ? kind.getByRole("button", { name: "Other", exact: true })
                : people.getByRole("radio", { name: /guest/ });
            const status = dialog.locator('.track-meta-kind [role="status"]');
            const note = status.locator("p");
            await expect(status).toBeEmpty();
            for (const button of await buttons.all())
              await expect(button).toBeEnabled();
            for (const radio of await radios.all())
              await expect(radio).toBeEnabled();
            if (short) {
              await page.setViewportSize({ width: 320, height: 568 });
              await setRootFontSize(page, 32);
              await expect(
                page.locator(".sys-inspector--takeover"),
              ).toBeVisible();
            }
            if (short && field === "Kind") {
              await buttons.first().focus();
              for (let i = 0; i < 3; i++) {
                const button = buttons.nth(i);
                await expect(button).toBeFocused();
                await expect
                  .poll(
                    async () => (await controlGeometry(button)).fullyVisible,
                  )
                  .toBe(true);
                await page.keyboard.press("Tab");
              }
              await expect(
                dialog.getByRole("spinbutton", { name: "Level" }),
              ).toBeFocused();
            }
            await target.scrollIntoViewIfNeeded();
            const beforeGeometry = await controlGeometry(target);
            let finish!: () => void;
            const held = new Promise<void>((resolve) => {
              finish = resolve;
            });
            const commands: {
              type: string;
              payload: Record<string, unknown>;
            }[] = [];
            const response = page.waitForResponse(
              (r) =>
                r.url().includes("/api/document/command") &&
                r.request().postDataJSON()?.type === "SetTrackMeta",
            );
            await page.route("**/api/document/command**", async (route) => {
              const command = route.request().postDataJSON();
              if (command?.type === "SetTrackMeta") {
                commands.push(command);
                await held;
              }
              await route.continue();
            });
            try {
              if (viewport.width < 500) await target.tap();
              else await target.press("Enter");
              await expect.poll(() => commands.length).toBe(1);
              await expect(note).toHaveText(META_WAIT);
              await expect(
                dialog.getByRole("status").filter({ hasText: META_WAIT }),
              ).toHaveCount(1);
              const noteId = await note.getAttribute("id");
              expect(noteId).toBeTruthy();
              for (const button of await buttons.all()) {
                await expect(button).toBeDisabled();
                await expect(button).toHaveAccessibleDescription(META_WAIT);
                await expect(button).toHaveAttribute(
                  "aria-describedby",
                  noteId!,
                );
              }
              if (field === "Person") {
                for (const radio of await radios.all()) {
                  await expect(radio).toBeEnabled();
                  await expect(radio).toHaveAccessibleDescription(META_WAIT);
                  await expect(radio).toHaveAttribute(
                    "aria-describedby",
                    noteId!,
                  );
                }
                await expect(target).toHaveAttribute("aria-checked", "true");
              } else {
                const effectNote = dialog.locator(
                  '[data-row="effect-wait"] .track-effect-wait',
                );
                await expect(effectNote).toHaveText(META_WAIT);
                for (const effect of await dialog.getByRole("switch").all()) {
                  await expect(effect).toBeDisabled();
                  await expect(effect).toHaveAccessibleDescription(META_WAIT);
                  await expect(effect).toHaveAttribute(
                    "aria-describedby",
                    (await effectNote.getAttribute("id"))!,
                  );
                }
              }
              const initialActive = await controlGeometry(target);
              const initialNote = await controlGeometry(note);
              if (!initialActive.fullyVisible || !initialNote.fullyVisible) {
                const clip = initialNote.measured[0].clip;
                const bottom = Math.max(
                  initialActive.rect.bottom,
                  initialNote.rect.bottom,
                );
                const top = Math.min(
                  initialActive.rect.top,
                  initialNote.rect.top,
                );
                if (bottom > clip.bottom)
                  await wheelInspector(
                    page,
                    [],
                    Math.ceil(bottom - clip.bottom),
                  );
                else if (top < clip.top)
                  await wheelInspector(page, [], Math.floor(top - clip.top));
              }
              const activeGeometry = await controlGeometry(target);
              const noteGeometry = await controlGeometry(note);
              await info.attach("held-geometry", {
                body: JSON.stringify(
                  {
                    beforeGeometry,
                    initialActive,
                    initialNote,
                    activeGeometry,
                    noteGeometry,
                  },
                  null,
                  2,
                ),
                contentType: "application/json",
              });
              await page.screenshot({ path: info.outputPath("held.png") });
              expect(
                activeGeometry.fullyVisible,
                JSON.stringify(activeGeometry),
              ).toBe(true);
              expect(
                activeGeometry.hitsControl,
                JSON.stringify(activeGeometry),
              ).toBe(true);
              expect(
                noteGeometry.fullyVisible,
                JSON.stringify(noteGeometry),
              ).toBe(true);
              expect(
                noteGeometry.hitsControl,
                JSON.stringify(noteGeometry),
              ).toBe(true);
              expect(
                activeGeometry.rect.bottom <= noteGeometry.rect.top ||
                  noteGeometry.rect.bottom <= activeGeometry.rect.top,
              ).toBe(true);
              if (short && field === "Kind")
                expect(activeGeometry.rect.height).toBeGreaterThanOrEqual(88);
              if (field === "Person") await expect(target).toBeFocused();
              await expectPageAxeClean(page, ".sys-inspector");
            } finally {
              finish();
            }
            expect((await response).ok()).toBe(true);
            for (const button of await buttons.all()) {
              await expect(button).toBeEnabled();
              await expect(button).toHaveAccessibleDescription(
                (await button.getAttribute("data-tip")) ?? "",
              );
            }
            for (const radio of await radios.all())
              await expect(radio).toHaveAccessibleDescription(
                (await radio.getAttribute("data-tip")) ?? "",
              );
            await expect(status).toBeEmpty();
            await expect(
              dialog.getByText(META_WAIT, { exact: true }),
            ).toHaveCount(0);
            for (const effect of await dialog.getByRole("switch").all()) {
              await expect(effect).toBeEnabled();
              await expect(effect).not.toHaveAttribute("aria-describedby");
            }
            expect(commands).toHaveLength(1);
            expect(commands[0].payload).toMatchObject({
              track_id: track.id,
              ...(field === "Kind" ? { role: "sfx" } : { speaker: "guest" }),
            });
            const saved = await page.request.get(
              `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
            );
            expect(saved.ok()).toBe(true);
            const current = (await saved.json()).tracks.find(
              (row: { id: string }) => row.id === track.id,
            );
            expect(current).toMatchObject(
              field === "Kind" ? { role: "sfx" } : { speaker: "guest" },
            );
            await expectPageAxeClean(page, ".sys-inspector");
          },
          undefined,
          (prefix) => {
            const fixture = emptyEnvelopeProject(prefix);
            if (field === "Kind") {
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
            }
            return fixture;
          },
        );
      });
    }
  });
}
