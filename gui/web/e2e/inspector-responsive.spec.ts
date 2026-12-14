import fs from "node:fs";
import { expect, type Page } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import {
  acceptedEnvelopeCommand,
  addEnvelopePoint,
  dismissToast,
  type EnvelopeCommand,
  emptyEnvelopeProject,
  envelopeSnapshot,
  envelopeTrack,
  expectEnvelopeMutation,
  inspectEnvelopePoint,
  observeEnvelopeCommands,
  openEnvelopePoint,
  pointSheet,
  setPointField,
} from "./envelopeCreationEvidence";
import {
  captureInspector,
  controlGeometry,
  exposeControl,
  nativeTabTo,
  pointerControl,
  visibleFocus,
  wheelInspector,
} from "./inspectorResponsiveEvidence";
import { type InteractionReceipt, test } from "./interactionEvidence";
import { rememberInspectorDetent } from "./phoneTimeline";
import { withShareableProject } from "./shareableProject";
import {
  closeTools,
  inspectSelection,
  openProjectWithPreparedPlayback,
  openToolsIfFolded,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import { inspectTrack } from "./trackHeader";

const pointInspectTrack = (
  page: Page,
  label: string,
  receipts: InteractionReceipt[],
) =>
  inspectTrack(page, label, (button) =>
    pointerControl(page, button, receipts, true),
  );

test.describe("root32 phone envelope keyboard restoration", () => {
  test.use({ viewport: { width: 360, height: 740 }, reducedMotion: "reduce" });
  test("native point entry edits, undoes and closes the Inspector", async ({
    page,
    receipts,
    browserName,
  }, info) => {
    await withShareableProject(
      async (projectPath) => {
        const track = envelopeTrack(projectPath);
        const observer = observeEnvelopeCommands(
          page,
          projectPath,
          track.id,
          receipts,
        );
        try {
          const origin = await setup(
            page,
            projectPath,
            "dark",
            32,
            receipts,
            track.id,
          );
          await observer.verifyAssets();
          await pointInspectTrack(page, track.label, receipts);
          await pointerControl(
            page,
            page.getByRole("button", {
              name: "Show volume envelope",
              exact: true,
            }),
            receipts,
          );
          const trackInspector = page.getByRole("dialog", {
            name: "Inspector",
          });
          await trackInspector.getByRole("button", { name: "Close" }).click();
          await expect(trackInspector).toBeHidden();
          const created = await acceptedEnvelopeCommand(
            page,
            "SetEnvelope",
            () => addEnvelopePoint(page, { trackId: track.id, share: 0.5 }),
          );
          expect(created.command.payload.expected_points).toEqual([]);
          const saved = envelopeSnapshot(projectPath, track.id);
          expectEnvelopeMutation(origin, saved, track.id);
          expect(saved.points).toHaveLength(3);
          const selectedPoint = saved.points[1]!;
          expect(selectedPoint.time).toBeCloseTo(30, 6);
          expect(selectedPoint.value).toBe(1);
          await inspectEnvelopePoint(page);
          const dialog = pointSheet(page);
          const close = dialog.getByRole("button", { name: "Close" });
          await expect(close).toBeVisible();
          await close.click();
          await expect(dialog).toBeHidden();

          const point = page.getByRole("slider", {
            name: `Envelope point ${saved.points.indexOf(selectedPoint) + 1}`,
            exact: true,
          });
          const tabKey = browserName === "webkit" ? "Alt+Tab" : "Tab";
          receipts.push({
            checkpoint: "keyboard-phase-start",
            observation: {
              setup:
                "Pointer-created and selected the visible mid-lane point; pointer-closed its Inspector.",
              input: "Native keyboard actions only from this point onward.",
              browserName,
              tabKey,
            },
          });
          await nativeTabTo(page, point, receipts, tabKey);
          await page.keyboard.press("Enter");
          await expect(point).toHaveAttribute("aria-current", "true");
          await page.keyboard.press("i");
          await expect(dialog).toBeVisible();

          const level = dialog.getByRole("spinbutton", {
            name: "Level",
            exact: true,
          });
          const changed = await acceptedEnvelopeCommand(
            page,
            "SetEnvelope",
            async () => {
              await nativeTabTo(page, level, receipts, tabKey);
              await page.keyboard.press("Enter");
              const textbox = dialog.getByRole("textbox", {
                name: "Level",
                exact: true,
              });
              await expect(textbox).toBeVisible();
              await page.keyboard.press("ControlOrMeta+A");
              await page.keyboard.type("0.75");
              await page.keyboard.press("Enter");
            },
          );
          expect(changed.command.payload.points).toEqual(
            saved.points.map((savedPoint) =>
              savedPoint.id === selectedPoint.id
                ? { ...savedPoint, value: 0.75 }
                : savedPoint,
            ),
          );
          await expect
            .poll(() => envelopeSnapshot(projectPath, track.id).points)
            .toEqual(changed.command.payload.points);
          const edited = envelopeSnapshot(projectPath, track.id);
          expectEnvelopeMutation(saved, edited, track.id);

          const focusedClose = dialog.getByRole("button", { name: "Close" });
          await nativeTabTo(page, focusedClose, receipts, tabKey);
          const historyBeforeUndo = envelopeSnapshot(projectPath, track.id);
          const undo = await acceptedEnvelopeCommand(page, "UndoHistory", () =>
            page.keyboard.press("ControlOrMeta+z"),
          );
          expect(undo.reply).toMatchObject({ ok: true });
          await expect
            .poll(() => envelopeSnapshot(projectPath, track.id).points)
            .toEqual(saved.points);
          const restored = envelopeSnapshot(projectPath, track.id);
          expect(restored.history?.cursor).toBe(saved.history?.cursor);
          expect(restored.unchanged).toEqual(historyBeforeUndo.unchanged);
          expect(restored.otherEnvelopes).toEqual(
            historyBeforeUndo.otherEnvelopes,
          );

          const terminalCommands = observer.commands.length;
          const terminalHistory = restored.history;
          await visibleFocus(focusedClose, receipts, "keyboard-close-focused");
          await page.keyboard.press("Enter");
          await expect(dialog).toBeHidden();
          await expect(point).toBeFocused();
          await visibleFocus(point, receipts, "keyboard-point-returned");
          const returnedGeometry = await controlGeometry(point);
          expect(
            returnedGeometry.focusIndicator,
            JSON.stringify(returnedGeometry),
          ).toMatchObject({ state: "outline", full: true });
          await captureInspector(
            page,
            info,
            receipts,
            "keyboard-restoration-terminal",
          );
          expect(observer.commands).toHaveLength(terminalCommands);
          expect(envelopeSnapshot(projectPath, track.id).history).toEqual(
            terminalHistory,
          );
          expect(envelopeSnapshot(projectPath, track.id).points).toEqual(
            saved.points,
          );
        } finally {
          await observer.retain();
        }
      },
      undefined,
      emptyEnvelopeProject,
    );
  });
});

const viewports = [
  { width: 360, height: 740 },
  { width: 360, height: 800 },
  { width: 667, height: 360 },
  { width: 820, height: 1180 },
  { width: 1440, height: 900 },
];
async function setup(
  page: Page,
  projectPath: string,
  theme: "light" | "dark",
  rootFont: number,
  receipts: InteractionReceipt[],
  baselineTrackId: string,
): Promise<ReturnType<typeof envelopeSnapshot>> {
  // A phone's or tablet's timeline selections open the drawer at full, with
  // the inspector.
  if (page.viewportSize()!.width < 1000) {
    await rememberInspectorDetent(page, "full");
  }
  await openProjectWithPreparedPlayback(page, projectPath);
  const baseline = envelopeSnapshot(projectPath, baselineTrackId);
  if (page.viewportSize()!.width < 720) {
    // A frame too short for its rows folds the surface switch into Tools.
    const folded = await openToolsIfFolded(page);
    await pointerControl(
      page,
      page
        .getByRole("group", { name: "Edit surface" })
        .getByRole("button", { name: "Timeline", exact: true }),
      receipts,
    );
    if (folded) await closeTools(page);
  }
  await expect(
    page.locator('.timeline-scroll .track-headers:not([aria-busy="true"])'),
  ).toBeVisible();
  await setTheme(page, theme);
  await page.locator("html").evaluate((html, px) => {
    html.style.fontSize = `${px}px`;
  }, rootFont);
  receipts.push({
    checkpoint: "scaling-evidence-label",
    observation: {
      rootFont,
      evidence:
        rootFont === 32
          ? "200% CSS root-font simulation (32px); not browser/OS zoom, physical device, or software keyboard evidence"
          : "Normal 16px CSS root text in desktop Chromium",
      viewport: page.viewportSize(),
      theme,
    },
  });
  return baseline;
}
async function openClip(page: Page, receipts: InteractionReceipt[]) {
  await dismissToast(page);
  const hit = page.locator(".lane-row .clip-hit").first();
  const geometry = await hit.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    const scroll = element.closest(".timeline-scroll")!.getBoundingClientRect();
    const left = Math.max(rect.left, scroll.left),
      right = Math.min(rect.right, scroll.right, innerWidth);
    const top = Math.max(rect.top, scroll.top),
      bottom = Math.min(rect.bottom, scroll.bottom, innerHeight);
    // The selected point and the level line sit at the clip's centre.
    const candidates = [
      [0.25, 0.25],
      [0.75, 0.25],
      [0.25, 0.75],
      [0.5, 0.5],
    ].map(([x, y]) => ({
      x: left + (right - left) * x!,
      y: top + (bottom - top) * y!,
    }));
    const point =
      candidates.find(
        (candidate) =>
          document.elementFromPoint(candidate.x, candidate.y) === element,
      ) ?? candidates[0]!;
    return {
      point,
      visibleCanvas: { left, right, top, bottom },
      hits: document.elementFromPoint(point.x, point.y) === element,
    };
  });
  receipts.push({
    checkpoint: "clip-visible-canvas-entry",
    observation: geometry,
  });
  expect(geometry.hits).toBe(true);
  await page.screenshot();
  await page.mouse.click(geometry.point.x, geometry.point.y);
  await inspectSelection(page);
  await expect(
    page.getByRole("spinbutton", { name: "Source start", exact: true }),
  ).toBeVisible();
}

for (const {
  cell: { viewport, rootFont },
  theme,
  reducedMotion,
} of withAppearance(
  viewports.flatMap((viewport) =>
    [16, 32]
      .filter((rootFont) => !(rootFont === 32 && viewport.height === 360))
      .map((rootFont) => ({ viewport, rootFont })),
  ),
)) {
  test.describe(`responsive inspector ${viewport.width}x${viewport.height} root${rootFont} ${theme}`, () => {
    test.use({
      viewport,
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    test("pointer identity, full point controls and Clip inspector ordinary scrolling", async ({
      page,
      receipts,
    }, info) => {
      await withShareableProject(
        async (projectPath) => {
          const track = envelopeTrack(projectPath);
          const observer = observeEnvelopeCommands(
            page,
            projectPath,
            track.id,
            receipts,
          );
          try {
            const origin = await setup(
              page,
              projectPath,
              theme,
              rootFont,
              receipts,
              track.id,
            );
            await observer.verifyAssets();
            await captureInspector(
              page,
              info,
              receipts,
              "before-visible-pointer-entry",
            );
            await pointInspectTrack(page, track.label, receipts);
            const trackInspector = page.getByRole("dialog", {
              name: "Inspector",
            });
            for (const name of [`Mute ${track.label}`, `Solo ${track.label}`]) {
              await exposeControl(
                page,
                trackInspector.getByRole("button", { name, exact: true }),
                receipts,
              );
            }
            const trackLevel = trackInspector.getByRole("spinbutton", {
              name: "Level",
              exact: true,
            });
            await exposeControl(page, trackLevel, receipts);
            await captureInspector(
              page,
              info,
              receipts,
              "track-level-full-control",
            );
            const clearClip = trackInspector.getByRole("button", {
              name: `Clear clip light for ${track.label}`,
              exact: true,
            });
            await exposeControl(page, clearClip, receipts);
            const controlFonts = await Promise.all(
              [
                clearClip,
                trackInspector.getByRole("button", {
                  name: "Show volume envelope",
                  exact: true,
                }),
              ].map((control) =>
                control.evaluate(
                  (element) => getComputedStyle(element).fontSize,
                ),
              ),
            );
            expect(controlFonts[0]).toBe(controlFonts[1]);
            receipts.push({
              checkpoint: "Clear-clip-shared-theme-text-scale",
              observation: {
                rootFont,
                controlFonts,
                clearDisabled: await clearClip.isDisabled(),
              },
            });
            await captureInspector(
              page,
              info,
              receipts,
              "track-clear-clip-full-control",
            );
            for (const control of [
              trackInspector.getByLabel("Name", { exact: true }),
              trackInspector
                .getByRole("radiogroup", { name: "Person" })
                .getByRole("radio")
                .first(),
              trackInspector.getByLabel("Kind", { exact: true }),
            ]) {
              await exposeControl(page, control, receipts);
            }
            expect(envelopeSnapshot(projectPath, track.id)).toEqual(origin);
            await pointerControl(
              page,
              page.getByRole("button", {
                name: "Show volume envelope",
                exact: true,
              }),
              receipts,
            );
            const first = await acceptedEnvelopeCommand(
              page,
              "SetEnvelope",
              () => addEnvelopePoint(page),
            );
            await inspectEnvelopePoint(page);
            const initialPoints = first.command.payload.points!;
            await expect
              .poll(() => envelopeSnapshot(projectPath, track.id).points)
              .toEqual(initialPoints);
            const saved = envelopeSnapshot(projectPath, track.id);
            expectEnvelopeMutation(origin, saved, track.id);
            const dialog = pointSheet(page);
            const time = dialog.getByRole("spinbutton", {
              name: "Time",
              exact: true,
            });
            const level = dialog.getByRole("spinbutton", {
              name: "Level",
              exact: true,
            });
            for (const control of [
              time,
              level,
              dialog.getByRole("button", {
                name: /^Remove (point|volume envelope)$/,
              }),
            ]) {
              await exposeControl(page, control, receipts);
            }
            const shownTime = Number(await time.getAttribute("aria-valuenow"));
            const point = initialPoints.find(
              (item) => item.time === shownTime,
            )!;
            await captureInspector(
              page,
              info,
              receipts,
              "point-fields-full-controls",
            );
            const changed = await acceptedEnvelopeCommand(
              page,
              "SetEnvelope",
              () => setPointField(page, "Level", "0.75"),
            );
            expect(changed.command.payload.points).toEqual(
              saved.points.map((savedPoint) =>
                savedPoint.id === point.id
                  ? { ...savedPoint, value: 0.75 }
                  : savedPoint,
              ),
            );
            await expect
              .poll(() => envelopeSnapshot(projectPath, track.id).points)
              .toEqual(changed.command.payload.points);
            const edited = envelopeSnapshot(projectPath, track.id);
            expectEnvelopeMutation(saved, edited, track.id);
            await dismissToast(page, "Envelope point changed");
            const commandCount = observer.commands.length;
            await wheelInspector(page, receipts, 220);
            await expect(level).toHaveAttribute("aria-valuenow", "0.75");
            expect(observer.commands).toHaveLength(commandCount);
            await exposeControl(page, time, receipts);
            const timeBounds = await time.boundingBox();
            expect(timeBounds).not.toBeNull();
            receipts.push({
              checkpoint: "time-field-wheel",
              observation: { point: timeBounds, delta: 220, shownTime },
            });
            await time.hover();
            const timeWheel = await time.evaluateHandle((element) => {
              const trusted: boolean[] = [];
              element.addEventListener(
                "wheel",
                (event) => {
                  requestAnimationFrame(() =>
                    requestAnimationFrame(() => trusted.push(event.isTrusted)),
                  );
                },
                { capture: true, once: true },
              );
              return trusted;
            });
            await page.mouse.wheel(0, 220);
            await expect.poll(() => timeWheel.jsonValue()).toEqual([true]);
            await timeWheel.dispose();
            await expect(time).toHaveAttribute(
              "aria-valuenow",
              String(shownTime),
            );
            expect(observer.commands).toHaveLength(commandCount);
            expect(envelopeSnapshot(projectPath, track.id)).toEqual(edited);
            receipts.push({
              checkpoint: "exact-Applied-identities-and-history",
              observation: { first, changed, origin, saved, edited },
            });
            const close = page.getByRole("button", {
              name: "Close",
              exact: true,
            });
            if (await close.count())
              await pointerControl(page, close, receipts);
            await openClip(page, receipts);
            for (const label of ["Fade in", "Fade out"]) {
              await exposeControl(
                page,
                page.getByLabel(label, { exact: true }),
                receipts,
              );
            }
            await exposeControl(
              page,
              page.getByRole("button", { name: "Seek join", exact: true }),
              receipts,
            );
            await captureInspector(
              page,
              info,
              receipts,
              "clip-inspector-full-actions",
            );
            expect(envelopeSnapshot(projectPath, track.id)).toEqual(edited);
          } finally {
            await observer.retain();
          }
        },
        undefined,
        emptyEnvelopeProject,
      );
    });
  });
}

function manyPointLongNameProject(prefix: string) {
  const fixture = emptyEnvelopeProject(prefix);
  const project = JSON.parse(fs.readFileSync(fixture.projectPath, "utf8"));
  const track = project.timeline.tracks[0];
  track.label =
    "Reference dialogue with a deliberately long descriptive track name";
  project.mix.automation_envelopes = [
    {
      track_id: track.id,
      parameter: "volume",
      points: [
        { id: "responsive-first", time: 0, value: 1 },
        { id: "responsive-middle", time: 10, value: 0.7 },
        { id: "responsive-last", time: 20, value: 1.2 },
      ],
    },
  ];
  fs.writeFileSync(
    fixture.projectPath,
    `${JSON.stringify(project, null, 2)}\n`,
  );
  return fixture;
}

test.describe("root32 phone many points and request recovery", () => {
  test.use({ viewport: { width: 360, height: 800 }, reducedMotion: "reduce" });
  test("long title, pending lock and wrapped failure keep the point fields and recovery actions reachable", async ({
    page,
    receipts,
  }, info) => {
    await withShareableProject(
      async (projectPath) => {
        const track = envelopeTrack(projectPath);
        const observer = observeEnvelopeCommands(
          page,
          projectPath,
          track.id,
          receipts,
        );
        let release = () => {};
        try {
          const saved = await setup(
            page,
            projectPath,
            "dark",
            32,
            receipts,
            track.id,
          );
          await pointInspectTrack(page, track.label, receipts);
          await pointerControl(
            page,
            page.getByRole("button", {
              name: "Show volume envelope",
              exact: true,
            }),
            receipts,
          );
          await expect(page.locator(".sys-env-point")).toHaveCount(3);
          await openEnvelopePoint(page, 3);
          const dialog = pointSheet(page);
          const time = dialog.getByRole("spinbutton", {
            name: "Time",
            exact: true,
          });
          const level = dialog.getByRole("spinbutton", {
            name: "Level",
            exact: true,
          });
          const remove = dialog.getByRole("button", {
            name: /^Remove (point|volume envelope)$/,
          });
          await exposeControl(page, time, receipts);
          await exposeControl(page, remove, receipts);
          const gate = new Promise<void>((resolve) => {
            release = resolve;
          });
          let requests = 0;
          const message =
            "This envelope changed while the point was open. Reload points, then try again.";
          await page.route(
            (url) => url.pathname === "/api/document/command",
            async (route) => {
              if (route.request().postDataJSON()?.type !== "SetEnvelope") {
                await route.continue();
                return;
              }
              requests += 1;
              await gate;
              await route.fulfill({
                status: 409,
                contentType: "application/json",
                body: JSON.stringify({ detail: message }),
              });
            },
          );
          await exposeControl(page, level, receipts);
          await setPointField(page, "Level", "0.8");
          await expect.poll(() => requests).toBe(1);
          for (const control of [time, level]) {
            await expect(control).toHaveAttribute("aria-readonly", "true");
            await exposeControl(page, control, receipts);
          }
          await wheelInspector(page, receipts, 220);
          await captureInspector(
            page,
            info,
            receipts,
            "pending-request-full-controls",
          );
          release();
          const alert = dialog.getByRole("alert");
          await expect(alert).toContainText(message);
          await exposeControl(page, alert, receipts);
          const reload = dialog.getByRole("button", {
            name: "Reload points",
            exact: true,
          });
          await exposeControl(page, reload, receipts);
          await captureInspector(
            page,
            info,
            receipts,
            "wrapped-failure-full-recovery",
          );
          await pointerControl(page, reload, receipts);
          await expect(alert).toHaveCount(0);
          expect(requests).toBe(1);
          expect(envelopeSnapshot(projectPath, track.id)).toEqual(saved);
        } finally {
          release();
          await observer.retain();
        }
      },
      undefined,
      manyPointLongNameProject,
    );
  });
});

const POINT_WAIT = "Wait for the current action to finish.";
for (const viewport of [
  { width: 1280, height: 720 },
  { width: 390, height: 844 },
  { width: 320, height: 568 },
]) {
  test.describe(`Envelope wait ${viewport.width}`, () => {
    test.use({
      viewport,
      hasTouch: viewport.width < 500,
      isMobile: viewport.width < 500,
      reducedMotion: "reduce",
    });
    for (const setting of [
      { name: "Time", value: "18.5", change: { time: 18.5 } },
      { name: "Level", value: "0.8", change: { value: 0.8 } },
    ] as const) {
      test(`explains the held ${setting.name} save and recovers`, async ({
        page,
        receipts,
      }, info) => {
        await withShareableProject(
          async (projectPath) => {
            const track = envelopeTrack(projectPath);
            if (viewport.width === 320)
              await page.setViewportSize({ width: 390, height: 844 });
            const before = await setup(
              page,
              projectPath,
              "dark",
              16,
              receipts,
              track.id,
            );
            await pointInspectTrack(page, track.label, receipts);
            await pointerControl(
              page,
              page.getByRole("button", {
                name: "Show volume envelope",
                exact: true,
              }),
              receipts,
            );
            await expect(page.locator(".sys-env-point")).toHaveCount(3);
            await openEnvelopePoint(page, 3);
            if (viewport.width === 320) {
              await page.setViewportSize(viewport);
              await page.locator("html").evaluate((node) => {
                node.style.fontSize = "32px";
              });
            }
            const dialog = pointSheet(page);
            const time = dialog.getByRole("spinbutton", {
              name: "Time",
              exact: true,
            });
            const level = dialog.getByRole("spinbutton", {
              name: "Level",
              exact: true,
            });
            const active = setting.name === "Time" ? time : level;
            const note = dialog.getByText(POINT_WAIT, { exact: true });
            await expect(note).toHaveCount(0);
            let release!: () => void;
            const gate = new Promise<void>((resolve) => {
              release = resolve;
            });
            const requests: EnvelopeCommand[] = [];
            await page.route(
              (url) => url.pathname === "/api/document/command",
              async (route) => {
                const command = route
                  .request()
                  .postDataJSON() as EnvelopeCommand;
                if (command.type === "SetEnvelope") {
                  requests.push(command);
                  await gate;
                }
                await route.continue();
              },
            );
            try {
              await exposeControl(page, active, receipts);
              const beforeGeometry = await controlGeometry(active);
              await setPointField(page, setting.name, setting.value);
              await expect.poll(() => requests.length).toBe(1);
              for (const field of [time, level]) {
                await expect(field).toHaveAttribute("aria-readonly", "true");
                await expect(field).toHaveAccessibleDescription(POINT_WAIT);
                await expect(field).toHaveAttribute(
                  "aria-describedby",
                  (await note.getAttribute("id")) ?? "missing",
                );
              }
              await expect(
                dialog.getByRole("status").filter({ hasText: POINT_WAIT }),
              ).toHaveCount(1);
              await expect(active).toBeFocused();
              const initialActive = await controlGeometry(active);
              const initialNote = await controlGeometry(note);
              expect(
                initialActive.fullyVisible,
                JSON.stringify(initialActive),
              ).toBe(true);
              expect(
                initialActive.hitsControl,
                JSON.stringify(initialActive),
              ).toBe(true);
              if (viewport.width === 320 && !initialNote.fullyVisible) {
                const measured = initialNote.measured[0];
                await wheelInspector(
                  page,
                  receipts,
                  Math.ceil(measured.rect.bottom - measured.clip.bottom),
                );
              }
              await expect(active).toBeFocused();
              expect(
                await note.evaluate(
                  (element) => (element as HTMLElement).tabIndex,
                ),
              ).toBe(-1);
              const activeGeometry = await controlGeometry(active);
              const noteGeometry = await controlGeometry(note);
              receipts.push({
                checkpoint: "held-point-wait",
                observation: {
                  beforeGeometry,
                  initialActive,
                  initialNote,
                  activeGeometry,
                  noteGeometry,
                },
              });
              await page.screenshot({ path: info.outputPath("waiting.png") });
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
              const valueGeometry = await controlGeometry(
                active.locator(".sys-scrub-value"),
              );
              expect(
                valueGeometry.fullyVisible,
                JSON.stringify(valueGeometry),
              ).toBe(true);
              if (viewport.width === 320) {
                const label = active
                  .locator("xpath=ancestor::*[@data-row][1]")
                  .locator(".sys-inspector-label");
                const labelBox = await label.boundingBox();
                const activeBox = await active.boundingBox();
                expect(
                  labelBox &&
                    activeBox &&
                    labelBox.y + labelBox.height <= activeBox.y + 1,
                ).toBeTruthy();
              }
              await expectPageAxeClean(page, ".sys-inspector");
              await active.press("ArrowUp");
            } finally {
              release();
            }
            for (const field of [time, level]) {
              await expect(field).not.toHaveAttribute("aria-readonly", "true");
              await expect(field).not.toHaveAttribute("aria-describedby");
            }
            await expect(note).toHaveCount(0);
            await expect(active).toBeFocused();
            const expected = before.points.map((p) =>
              p.id === "responsive-last" ? { ...p, ...setting.change } : p,
            );
            await expect
              .poll(() => envelopeSnapshot(projectPath, track.id).points)
              .toEqual(expected);
            expect(requests).toHaveLength(1);
            expect(requests[0]!.payload.points).toEqual(expected);
            expect(requests[0]!.payload.expected_points).toEqual(before.points);
            expectEnvelopeMutation(
              before,
              envelopeSnapshot(projectPath, track.id),
              track.id,
            );
          },
          undefined,
          manyPointLongNameProject,
        );
      });
    }
  });
}
