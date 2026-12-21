import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectReadingSurfaceAxeClean, expectSurfaceAxeClean } from "./axe";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { e2eProjectPath, repoRoot } from "./env";
import { chooseHomeMenuItem, openHome } from "./home";
import {
  expectNoHorizontalScroll,
  expectTouchTargets,
  mockBootstrap,
  prepare,
  shot,
} from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";
import { e2eRuntimeEnv } from "./runtimeEnv";
import { withShareableProject } from "./shareableProject";
import {
  goToStage,
  openProject,
  openProjectDialog,
  openProjectWithPreparedPlayback,
} from "./stageNav";
import { withAppearance } from "./theme";

test("Home palette and Settings open the same Segment library sheet", async ({
  page,
}) => {
  await openHome(page);
  await page.keyboard.press("?");
  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill("Segment library");
  await search.press("Enter");
  const library = page.getByRole("dialog", { name: "Segment library" });
  await expect(library).toBeVisible();
  await expect(
    page.getByRole("dialog", { name: "Commands and shortcuts" }),
  ).toBeHidden();
  await library.getByRole("button", { name: "Close", exact: true }).click();
  await expect(library).toBeHidden();
  await chooseHomeMenuItem(page, "Settings");
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("button", { name: "Segment library" }).click();
  await expect(settings).toBeHidden();
  await expect(library).toBeVisible();
  await library.getByRole("button", { name: "Close", exact: true }).click();
  await expect(library).toBeHidden();
});

test.describe("project library palette on a touch phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });
  test("opens the existing library without leaving the project", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const url = page.url();
    await openProjectDialog(page, "palette");
    const search = page.getByRole("combobox", { name: "Search commands" });
    await search.fill("Segment library");
    await page.getByRole("option", { name: /^Segment library/ }).tap();
    const library = page.getByRole("dialog", { name: "Segment library" });
    await expect(library).toBeVisible();
    await expect(
      page.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeHidden();
    await library.getByRole("button", { name: "Close", exact: true }).tap();
    await expect(library).toBeHidden();
    expect(page.url()).toBe(url);
  });
});

type MockRow = Record<string, unknown>;

const LIBRARY: MockRow[] = [
  {
    id: "intro-9f3a",
    name: "Cold open",
    kind: "intro",
    version: 1,
    versions: [1],
    clips: [{ audio: "intro.flac", offset_sec: 0, duration_sec: 12.4 }],
  },
  {
    id: "sponsor-21bc",
    name: "Acme sponsor read with a long name that has to wrap under text zoom",
    kind: "sponsor",
    version: 3,
    versions: [1, 2, 3],
    clips: [
      { audio: "a.flac", offset_sec: 0, duration_sec: 20 },
      { audio: "b.flac", offset_sec: 20, duration_sec: 14.6 },
    ],
  },
  {
    id: "outro-77de",
    version: 2,
    damaged: true,
    problem: "Version 2 has no readable audio: clips/outro.flac is missing.",
    code: "segment_media_invalid",
  },
];

function silence(): Buffer {
  const rate = 8000;
  const samples = Math.round(rate * 0.3);
  const header = Buffer.alloc(44);
  header.write("RIFF", 0);
  header.writeUInt32LE(36 + samples, 4);
  header.write("WAVEfmt ", 8);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(rate, 24);
  header.writeUInt32LE(rate, 28);
  header.writeUInt16LE(1, 32);
  header.writeUInt16LE(8, 34);
  header.write("data", 36);
  header.writeUInt32LE(samples, 40);
  return Buffer.concat([header, Buffer.alloc(samples, 128)]);
}

type Mock = { deletes: string[]; audio: string[] };

async function mockSegments(page: Page, rows: MockRow[]): Promise<Mock> {
  const mock: Mock = { deletes: [], audio: [] };
  const remaining = [...rows];
  await page.route(
    (url) => url.pathname.startsWith("/api/segments"),
    async (route) => {
      const url = new URL(route.request().url());
      const method = route.request().method();
      if (url.pathname === "/api/segments" && method === "GET") {
        await route.fulfill({ json: remaining });
        return;
      }
      const audio = url.pathname.match(/^\/api\/segments\/([^/]+)\/audio$/);
      if (audio && method === "GET") {
        mock.audio.push(`${audio[1]}?${url.searchParams.toString()}`);
        await route.fulfill({ contentType: "audio/wav", body: silence() });
        return;
      }
      const one = url.pathname.match(/^\/api\/segments\/([^/]+)$/);
      if (one && method === "DELETE") {
        const id = decodeURIComponent(one[1]);
        mock.deletes.push(id);
        const at = remaining.findIndex((row) => row.id === id);
        if (at >= 0) remaining.splice(at, 1);
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      await route.fallback();
    },
  );
  return mock;
}

async function expectInsideViewport(scope: Locator): Promise<void> {
  const width = await scope.page().evaluate(() => window.innerWidth);
  for (const control of await scope.getByRole("button").all()) {
    if (!(await control.isVisible())) continue;
    const box = await control.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(-1);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width + 1);
  }
}

const CELLS = [
  { name: "390x844", width: 390, height: 844, fontPx: null },
  { name: "320x568-200pct", width: 320, height: 568, fontPx: 32 },
] as const;

for (const { cell, theme, reducedMotion } of withAppearance(CELLS)) {
  test.describe(`segment library iphone ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 1,
    });

    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });
      await prepare(page, theme, true);
      await mockBootstrap(page);
    });

    test("Home lists the library as a fitted list with 44 px controls and removes a segment after asking", async ({
      page,
    }) => {
      const mock = await mockSegments(page, LIBRARY);
      await openHome(page);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      const section = page.getByRole("region", { name: "Segment library" });
      await expect(section).toBeVisible();
      const list = section.getByRole("list", { name: "Segment library" });
      await expect(list.getByRole("listitem")).toHaveCount(3);
      await expect(section.getByRole("table")).toHaveCount(0);
      await expect(section).toContainText("v3 · 3 versions");
      await expect(section).toContainText("Can't be played or inserted");
      await expect(section).toContainText("0:12");
      await expect(section).toContainText("0:35");
      await expectTouchTargets(section);
      await expectInsideViewport(section);
      await expectNoHorizontalScroll(page);
      await expectReadingSurfaceAxeClean(page);
      await shot(page, cell.name, theme, "segment-library-home");

      await section
        .getByRole("button", { name: "More actions for outro-77de" })
        .click();
      await page.getByRole("menuitem", { name: "Remove from library" }).click();
      const confirm = section.getByRole("group", { name: /Remove outro-77de/ });
      await expect(confirm).toContainText("every version");
      await expect(confirm).toContainText("can't be undone");
      await expect(confirm.getByRole("button", { name: "Keep" })).toBeFocused();
      await expectTouchTargets(section);
      await expectNoHorizontalScroll(page);
      await page.keyboard.press("Escape");
      await expect(confirm).toHaveCount(0);
      expect(mock.deletes).toEqual([]);

      await section
        .getByRole("button", { name: "More actions for outro-77de" })
        .click();
      await page.getByRole("menuitem", { name: "Remove from library" }).click();
      await confirm.getByRole("button", { name: "Remove" }).click();
      await expect(
        section.getByText("Removed outro-77de from the library."),
      ).toBeVisible();
      expect(mock.deletes).toEqual(["outro-77de"]);
      await expect(list.getByRole("listitem")).toHaveCount(2);
    });

    test("Play auditions one clip from the tap and Stop ends it", async ({
      page,
    }) => {
      const mock = await mockSegments(page, LIBRARY);
      await openHome(page);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      const section = page.getByRole("region", { name: "Segment library" });
      const play = section.getByRole("button", { name: "Play Cold open" });
      await play.click();
      await expect.poll(() => mock.audio.length).toBeGreaterThan(0);
      expect(mock.audio[0]).toMatch(/^intro-9f3a\?clip=0&version=1/);
      await expect(
        section.getByRole("button", { name: /^(Stop|Play) Cold open$/ }),
      ).toBeVisible();
      await expectNoHorizontalScroll(page);
    });

    test("Settings opens the Segment library sheet with the same rows", async ({
      page,
    }) => {
      await mockSegments(page, LIBRARY);
      await openHome(page);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await chooseHomeMenuItem(page, "Settings");
      await page
        .getByRole("dialog", { name: "Settings" })
        .getByRole("button", { name: "Segment library" })
        .click();
      const dialog = page.getByRole("dialog", { name: "Segment library" });
      await expect(dialog).toBeVisible();
      await expect(
        dialog
          .getByRole("list", { name: "Segment library" })
          .getByRole("listitem"),
      ).toHaveCount(3);
      await expectTouchTargets(dialog);
      await expectInsideViewport(dialog);
      await expectNoHorizontalScroll(page);
      await expectSurfaceAxeClean(page, '[role="dialog"]');
      await shot(page, cell.name, theme, "segment-library-sheet");
    });
  });
}

test.describe("segment library desktop", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("Home draws the library as a table with column headers", async ({
    page,
  }) => {
    await prepare(page, "light", true);
    await mockBootstrap(page);
    await mockSegments(page, LIBRARY);
    await openHome(page);
    const section = page.getByRole("region", { name: "Segment library" });
    const table = section.getByRole("table", { name: "Segment library" });
    await expect(table).toBeVisible();
    await expect(table.getByRole("columnheader")).toHaveText([
      "Audition",
      "Name",
      "Type",
      "Length",
      "Actions",
    ]);
    await expect(table.getByRole("row")).toHaveCount(4);
    await expectTouchTargets(section);
    await expectNoHorizontalScroll(page);
    await expectReadingSurfaceAxeClean(page);
    await shot(page, "1440x900", "light", "segment-library-home");
  });
});

const python = process.env.CI
  ? "python"
  : path.join(repoRoot, ".venv/bin/python");

function fixture(
  prefix: string,
  name: string,
  drift = true,
  chapter = false,
  holdChapter = false,
) {
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  registerE2eCleanupWorkspace(workspaceDir);
  const projectPath = execFileSync(
    python,
    [
      "-c",
      [
        "import sys",
        "from pathlib import Path",
        "from tests.daw_export_fixture import create_daw_export_project",
        "from podcast_mcp.models.timeline import TrackRole, ChapterMarker",
        "from podcast_mcp.segments.store import SegmentStore",
        "from podcast_mcp.segments.model import SEGMENT_JSON, segment_json",
        "from podcast_mcp.services.document.segment_capture import capture_segment",
        "from podcast_mcp.services.app import ProjectWorkspace",
        "from podcast_mcp.services.document import save_segment, report_segment_drift",
        "from podcast_mcp.models.actor import HostPerson, acting_as",
        "from podcast_mcp.services.document_sync import submit_segment_insert",
        "ws = create_daw_export_project(Path(sys.argv[1]).resolve())",
        "if sys.argv[5] == 'hold':",
        "    ws.project.chapters = [ChapterMarker(time=0, title='Opening')]",
        "    ws.save()",
        "store = SegmentStore()",
        "if sys.argv[4] == 'chapter':",
        "    folder = Path(sys.argv[1]) / 'chapter-capture'",
        "    captured = capture_segment(ws, name=sys.argv[2], directory=folder, clip_ids=['moved'], role=TrackRole.INTRO)",
        "    titled = captured.model_copy(update={'chapter_title': 'Synthetic welcome'})",
        "    (folder / SEGMENT_JSON).write_text(segment_json(titled), encoding='utf-8')",
        "    first = store.add(folder)",
        "else:",
        "    first = save_segment(ws, store, name=sys.argv[2], clip_ids=['moved'], role=TrackRole.INTRO)",
        "if sys.argv[3] == 'drift':",
        "    with acting_as(HostPerson('studio', 'e2e-fixture')):",
        "        submit_segment_insert(ws.path, first.id, 'end', version=first.version)",
        "    second = save_segment(ProjectWorkspace.open(ws.path, adopt=False), store, name=sys.argv[2], clip_ids=['overlap'], role=TrackRole.INTRO)",
        "    assert second.version == 2",
        "    rows = report_segment_drift(ws.path, store)",
        "    assert len(rows) == 1 and rows[0]['state'] == 'newer'",
        "print(ws.path)",
      ].join("\n"),
      workspaceDir,
      name,
      drift ? "drift" : "single",
      chapter ? "chapter" : "no-chapter",
      holdChapter ? "hold" : "free",
    ],
    {
      cwd: repoRoot,
      encoding: "utf8",
      env: e2eRuntimeEnv(process.env, `segment-drift-${process.pid}`),
    },
  ).trim();
  return { workspaceDir, projectPath };
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test(`a newer segment notice preserves copied audio at ${viewport.width}px`, async ({
    page,
  }, info) => {
    await page.setViewportSize(viewport);
    const name = "Synthetic intro";
    await withShareableProject(
      async (projectPath) => {
        await openProjectWithPreparedPlayback(page, projectPath);
        const title = page.getByText(`${name} has a newer version`);
        await expect(title).toBeVisible();
        const slot = page.locator(".sys-room-alert-slot");
        await expect(
          slot.getByText(/Select one copied clip to review/),
        ).toBeVisible();
        await expectSurfaceAxeClean(page, ".sys-room-alert-slot");
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(slot);
        await info.attach("version-notice", {
          body: await page.screenshot(),
          contentType: "image/png",
        });
        const saved = fs.readFileSync(projectPath);
        const raw = path.join(path.dirname(projectPath), "raw");
        const copied = fs
          .readdirSync(raw)
          .filter(
            (file) =>
              file.startsWith("segment-") &&
              fs.statSync(path.join(raw, file)).isFile(),
          )
          .map(
            (file) => [file, fs.readFileSync(path.join(raw, file))] as const,
          );
        expect(copied.length).toBeGreaterThan(0);
        await slot.getByRole("button", { name: "Keep current audio" }).click();
        await expect(title).toBeHidden();
        expect(fs.readFileSync(projectPath)).toEqual(saved);
        for (const [file, bytes] of copied) {
          expect(fs.readFileSync(path.join(raw, file))).toEqual(bytes);
        }
      },
      undefined,
      (prefix) => fixture(prefix, name),
    );
  });
}

const REUSE_VIEWPORTS = [
  { name: "SE portrait", width: 375, height: 667 },
  { name: "SE landscape", width: 667, height: 375 },
  { name: "15 Plus portrait", width: 430, height: 932 },
  { name: "15 Plus landscape", width: 932, height: 430 },
  { name: "iPad Pro 11 portrait", width: 834, height: 1194 },
  { name: "iPad Pro 11 landscape", width: 1194, height: 834 },
] as const;

for (const { cell, theme, reducedMotion } of withAppearance(REUSE_VIEWPORTS)) {
  test.describe(`segment reuse ${cell.name} browser viewport`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 1,
    });

    test("opens the real library, inserts one saved segment and undoes it", async ({
      page,
    }) => {
      const name = "Synthetic intro";
      await withShareableProject(
        async (projectPath) => {
          await page.emulateMedia({
            colorScheme: theme,
            reducedMotion: reducedMotion ? "reduce" : "no-preference",
          });
          await openProjectWithPreparedPlayback(page, projectPath);
          const timeline = () =>
            JSON.parse(fs.readFileSync(projectPath, "utf8")).timeline;
          const before = timeline();
          const chapters = () =>
            JSON.parse(fs.readFileSync(projectPath, "utf8")).editorial.chapters;
          const beforeChapters = chapters();
          const openPaletteCard = async (label: string) => {
            await openProjectDialog(page, "palette");
            const search = page.getByRole("combobox", {
              name: "Search commands",
            });
            await search.fill(label);
            await page
              .getByRole("option", { name: new RegExp(`^${label}`) })
              .tap();
            const dialog = page.getByRole("dialog", { name: label });
            await expect(dialog).toBeVisible();
            await expect(page.getByRole("dialog")).toHaveCount(1);
            await expect(
              page.getByRole("dialog", { name: "Commands and shortcuts" }),
            ).toBeHidden();
            await expect
              .poll(() =>
                page
                  .locator(
                    ".bottom-sheet-scrim:visible, .command-palette-scrim:visible",
                  )
                  .count(),
              )
              .toBeLessThanOrEqual(1);
            return dialog;
          };
          const library = await openPaletteCard("Segment library");
          await expect(library.getByText(name, { exact: true })).toBeVisible();
          await expectTouchTargets(library);
          await expectNoHorizontalScroll(page);
          await expectSurfaceAxeClean(page, '[role="dialog"]');
          await library
            .getByRole("button", { name: "Close", exact: true })
            .tap();
          await expect(library).toBeHidden();
          const insert = await openPaletteCard("Insert segment");
          const option = insert.getByRole("radio", { name: new RegExp(name) });
          const label = option.locator("xpath=ancestor::label[1]");
          await label.scrollIntoViewIfNeeded();
          expect(
            (await label.boundingBox())?.height ?? 0,
          ).toBeGreaterThanOrEqual(43);
          await label.tap();
          const apply = insert.getByRole("button", {
            name: "Insert",
            exact: true,
          });
          await expect(apply).toBeEnabled();
          await expect(
            insert.getByText("Adds the chapter Synthetic welcome at 0:00."),
          ).toBeVisible();
          await expectTouchTargets(insert);
          await expectNoHorizontalScroll(page);
          await expectSurfaceAxeClean(page, '[role="dialog"]');
          await apply.tap();
          await expect(insert).toBeHidden();
          await expect(page.locator(".ui-toast-region--app")).toContainText(
            "Added the chapter Synthetic welcome at 0:00",
          );
          await expect
            .poll(() =>
              chapters().some(
                (chapter: { title: string; time: number }) =>
                  chapter.title === "Synthetic welcome" && chapter.time === 0,
              ),
            )
            .toBe(true);
          await expect
            .poll(() => timeline().clips.length)
            .toBeGreaterThan(before.clips.length);
          const added = timeline().clips.filter(
            (clip: { segment_ref?: unknown }) => clip.segment_ref,
          );
          expect(added).toHaveLength(1);
          const raw = path.join(path.dirname(projectPath), "raw");
          expect(
            fs
              .readdirSync(raw)
              .some(
                (file) =>
                  file.startsWith("segment-") &&
                  fs.statSync(path.join(raw, file)).size > 0,
              ),
          ).toBe(true);
          await page
            .locator(".ui-toast-region--app")
            .getByRole("button", { name: "Undo", exact: true })
            .tap();
          await expect.poll(() => timeline().clips).toEqual(before.clips);
          await expect.poll(() => timeline().tracks).toEqual(before.tracks);
          await expect.poll(() => chapters()).toEqual(beforeChapters);
          await expect(page.getByRole("dialog")).toHaveCount(0);
          await expect(
            page.locator(
              ".bottom-sheet-scrim:visible, .command-palette-scrim:visible",
            ),
          ).toHaveCount(0);
        },
        undefined,
        (prefix) => fixture(prefix, name, false, true),
      );
    });
  });
}

test.describe("segment chapter conflict on a phone viewport", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    deviceScaleFactor: 1,
  });

  test("reports a skipped chapter from the real own-lane insert and keeps the holder", async ({
    page,
  }) => {
    const name = "Synthetic intro";
    const skipped =
      "Synthetic intro gets no chapter. Opening already starts at 0:00";
    await withShareableProject(
      async (projectPath) => {
        await openProjectWithPreparedPlayback(page, projectPath);
        const project = () => JSON.parse(fs.readFileSync(projectPath, "utf8"));
        const before = project();
        await openProjectDialog(page, "palette");
        await page
          .getByRole("combobox", { name: "Search commands" })
          .fill("Insert segment");
        await page.getByRole("option", { name: /^Insert segment/ }).tap();
        const insert = page.getByRole("dialog", { name: "Insert segment" });
        const label = insert
          .getByRole("radio", { name: new RegExp(name) })
          .locator("xpath=ancestor::label[1]");
        await label.scrollIntoViewIfNeeded();
        await label.tap();
        await insert
          .getByRole("radio", { name: /Play over the episode/ })
          .tap();
        await expect(insert.getByText(`${skipped}.`)).toBeVisible();
        const apply = insert.getByRole("button", {
          name: "Insert",
          exact: true,
        });
        await expect(apply).toBeEnabled();
        await apply.tap();
        await expect(insert).toBeHidden();
        const toast = page.locator(".ui-toast-region--app");
        await expect(toast).toContainText(skipped);
        await expect(toast).not.toContainText(
          "Added the chapter Synthetic welcome",
        );
        await expect
          .poll(() => project().timeline.clips.length)
          .toBeGreaterThan(before.timeline.clips.length);
        expect(project().editorial.chapters).toEqual(before.editorial.chapters);
        await toast.getByRole("button", { name: "Undo", exact: true }).tap();
        await expect
          .poll(() => project().timeline.clips)
          .toEqual(before.timeline.clips);
        expect(project().editorial.chapters).toEqual(before.editorial.chapters);
      },
      undefined,
      (prefix) => fixture(prefix, name, false, true, true),
    );
  });
});

type UpdatedClip = {
  id: string;
  source_id?: string;
  timeline_start: number;
  segment_ref?: { version: number };
};
const updateClips = (projectPath: string): UpdatedClip[] =>
  JSON.parse(fs.readFileSync(projectPath, "utf8")).timeline.clips;

function runUpdateFixture(args: string[]): string {
  return execFileSync(
    python,
    ["-m", "tests.segment_update_gui_fixture", ...args],
    {
      cwd: repoRoot,
      encoding: "utf8",
      env: e2eRuntimeEnv(process.env, `segment-update-${process.pid}`),
    },
  ).trim();
}

function updateFixture(prefix: string, copies: number) {
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  registerE2eCleanupWorkspace(workspaceDir);
  const projectPath = runUpdateFixture([
    "create",
    workspaceDir,
    String(copies),
  ]);
  return { projectPath, workspaceDir };
}

function updateMixHash(projectPath: string, label: string) {
  const proof = path.join(path.dirname(projectPath), `${label}.wav`);
  runUpdateFixture(["render", projectPath, proof]);
  return createHash("sha256").update(fs.readFileSync(proof)).digest("hex");
}

for (const scenario of [
  { width: 1440, height: 900, copies: 1, text: 16 },
  { width: 390, height: 844, copies: 2, text: 32 },
]) {
  test(`selected segment Update is explicit, compatible and undoable at ${scenario.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(scenario);
    await withShareableProject(
      async (projectPath) => {
        const original = updateClips(projectPath);
        const target = original.find((clip) => clip.segment_ref)!;
        const others = original.filter((clip) => clip.id !== target.id);
        const beforeMix =
          scenario.copies === 1 ? updateMixHash(projectPath, "Before") : null;
        await openProjectWithPreparedPlayback(page, projectPath);
        await goToStage(page, "edit");
        if (scenario.text === 32) await setRootFontSize(page, 32);
        const notice = page.locator(".sys-room-alert-slot");
        await expect(
          notice.getByText("Season intro has a newer version"),
        ).toBeVisible();
        await expect(
          notice.getByRole("button", { name: "Keep current audio" }),
        ).toBeVisible();
        await expect(
          notice.getByRole("button", { name: "Review update" }),
        ).toHaveCount(0);
        const hit = page.locator(`[data-clip-id="${target.id}"] .clip-hit`);
        await hit.click();
        const review = notice.getByRole("button", { name: "Review update" });
        await expect(review).toBeVisible({ timeout: 5000 });
        const saved = fs.readFileSync(projectPath);
        if (scenario.width === 1440) {
          await review.focus();
          await review.press("Enter");
        } else await review.click();
        const update = notice.getByRole("button", {
          name: "Update selected clip",
        });
        await expect(update).toBeVisible();
        expect(fs.readFileSync(projectPath)).toEqual(saved);
        if (scenario.width === 1440) {
          await page.keyboard.press("?");
          const search = page.getByRole("combobox", {
            name: "Search commands",
          });
          await search.fill("Segment library");
          await search.press("Enter");
          const library = page.getByRole("dialog", { name: "Segment library" });
          await expect(library).toBeVisible();
          await library
            .getByRole("button", { name: "Close", exact: true })
            .click();
          await expect(library).toBeHidden();
          await expect(update).toHaveCount(0);
          await expect(review).toBeVisible();
          await review.focus();
          await review.press("Enter");
          await expect(update).toBeVisible();
          expect(fs.readFileSync(projectPath)).toEqual(saved);
        }
        await expectSurfaceAxeClean(page, ".sys-room-alert-slot");
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(notice);
        if (scenario.width === 1440) {
          await update.focus();
          await update.press("Enter");
        } else await update.click();
        await expect
          .poll(
            () =>
              updateClips(projectPath).find((clip) => clip.id === target.id)
                ?.segment_ref?.version,
          )
          .toBe(target.segment_ref!.version + 1);
        expect(
          updateClips(projectPath).filter((clip) => clip.id !== target.id),
        ).toEqual(others);
        if (beforeMix) {
          const afterMix = updateMixHash(projectPath, "After");
          expect(afterMix).not.toBe(beforeMix);
          const beforeBytes = fs.statSync(
            path.join(path.dirname(projectPath), "Before.wav"),
          ).size;
          const afterBytes = fs.statSync(
            path.join(path.dirname(projectPath), "After.wav"),
          ).size;
          expect(afterBytes).toBe(beforeBytes);
        }
        await page
          .locator(".ui-toast-region--app")
          .getByRole("button", { name: "Undo", exact: true })
          .click();
        await expect.poll(() => updateClips(projectPath)).toEqual(original);
        if (beforeMix)
          expect(updateMixHash(projectPath, "Undo")).toBe(beforeMix);
      },
      undefined,
      (prefix) => updateFixture(prefix, scenario.copies),
    );
  });
}
