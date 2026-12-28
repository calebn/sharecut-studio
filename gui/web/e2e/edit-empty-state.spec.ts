import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { createEpisodeFromHome, openHome } from "./home";
import { switchE2eProject } from "./shareableProject";
import { goToStage } from "./stageNav";

type Viewport = {
  name: string;
  width: number;
  height: number;
  touch: boolean;
  phone: boolean;
};

const VIEWPORTS: Viewport[] = [
  { name: "laptop", width: 1280, height: 800, touch: false, phone: false },
  { name: "iPad", width: 820, height: 1180, touch: true, phone: false },
  { name: "phone", width: 390, height: 844, touch: true, phone: true },
];

const ABSENT_BUTTONS = [
  "Play",
  "Pause",
  "A",
  "B",
  "Original",
  "Edited",
  "Script",
  "Timeline",
  "Mix",
  "+",
  "Split",
  "Add chapter",
  "Record here",
  "Insert segment",
  "Zoom in",
  "Zoom out",
  "Fit session width",
  "Snap to cut points",
  "View options",
  "Show or hide Script",
  "Hear options",
  "Comment",
  "Back 15 seconds",
  "Forward 15 seconds",
];

async function withEmptyEdit(
  page: Page,
  body: () => Promise<void>,
): Promise<void> {
  assertDisposableE2eProject(e2eProjectPath);
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-empty-edit-"),
  );
  let registered = false;
  try {
    registered = registerE2eCleanupWorkspace(workspaceDir);
    if (!registered) {
      throw new Error("E2E workspace cleanup registration unavailable");
    }
    await openHome(page);
    await createEpisodeFromHome(page, { name: "Empty Edit", workspaceDir });
    const invite = page.getByRole("dialog", { name: "Invite" });
    await expect(invite).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(invite).toHaveCount(0);
    await goToStage(page, "edit");
    await body();
  } finally {
    try {
      await page.close();
    } finally {
      try {
        await switchE2eProject(e2eProjectPath);
      } finally {
        if (!registered) {
          fs.rmSync(workspaceDir, { recursive: true, force: true });
        }
      }
    }
  }
}

for (const vp of VIEWPORTS) {
  test.describe(`empty Edit stage on ${vp.name}`, () => {
    test.use({
      viewport: { width: vp.width, height: vp.height },
      hasTouch: vp.touch,
      isMobile: vp.phone,
    });

    test("shows one drop target with only Import audio and Record", async ({
      page,
    }) => {
      await withEmptyEdit(page, async () => {
        const main = page.getByRole("main", { name: "Edit" });
        const importAudio = main.locator(".sys-start--import");
        const record = main.locator(".sys-start--record");
        await expect(importAudio).toBeVisible();
        await expect(record).toBeVisible();

        const interactive = main.locator(
          "button, a[href], input, select, textarea, [role='button'], [role='tab'], [role='menuitem'], [role='slider'], [role='separator'][tabindex], [tabindex]:not([tabindex='-1'])",
        );
        await expect(interactive).toHaveCount(2);

        for (const name of ABSENT_BUTTONS) {
          await expect(
            page.getByRole("button", { name, exact: true }),
          ).toHaveCount(0);
        }
        await expect(
          page.getByRole("region", { name: "Playback controls" }),
        ).toHaveCount(0);
        await expect(page.getByRole("group", { name: "Player" })).toHaveCount(
          0,
        );
        await expect(page.getByRole("region", { name: "Script" })).toHaveCount(
          0,
        );
        await expect(page.getByText("No transcript yet")).toHaveCount(0);
        await expect(page.getByText("Import audio to play.")).toHaveCount(0);
        await expect(page.getByRole("group", { name: "Tracks" })).toHaveCount(
          0,
        );
        await expect(
          page.getByRole("group", { name: "Timeline view" }),
        ).toHaveCount(0);
        await expect(
          page.getByRole("toolbar", { name: "Edit actions" }),
        ).toHaveCount(0);
        await expect(
          page.getByRole("group", { name: "Edit surface" }),
        ).toHaveCount(0);
        await expect(
          page.getByRole("separator", { name: "Resize Script" }),
        ).toHaveCount(0);
        await expect(page.locator(".stage-frame-player")).toHaveCount(0);
        await expect(page.locator(".edit-dock")).toHaveCount(0);
        await expect(page.locator(".edit-script")).toHaveCount(0);

        await expect(
          main.getByText("One file per person works best."),
        ).toBeVisible();

        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - window.innerWidth,
        );
        expect(overflow).toBeLessThanOrEqual(0);
      });
    });

    if (vp.phone) {
      test("stacks two full-width tiles at least 64 px tall", async ({
        page,
      }) => {
        await withEmptyEdit(page, async () => {
          const main = page.getByRole("main", { name: "Edit" });
          const importBox = await main
            .locator(".sys-start--import")
            .boundingBox();
          const recordBox = await main
            .locator(".sys-start--record")
            .boundingBox();
          if (!importBox || !recordBox) throw new Error("tiles are missing");
          expect(importBox.width).toBeGreaterThanOrEqual(vp.width - 48);
          expect(recordBox.width).toBeGreaterThanOrEqual(vp.width - 48);
          expect(importBox.height).toBeGreaterThanOrEqual(64);
          expect(recordBox.height).toBeGreaterThanOrEqual(64);
          expect(recordBox.y).toBeGreaterThanOrEqual(
            importBox.y + importBox.height,
          );
          expect(Math.abs(importBox.x - recordBox.x)).toBeLessThanOrEqual(1);
          const mainBox = await main.boundingBox();
          if (!mainBox) throw new Error("main is missing");
          const top = importBox.y - mainBox.y;
          const bottom =
            mainBox.y + mainBox.height - (recordBox.y + recordBox.height);
          expect(Math.abs(top - bottom)).toBeLessThanOrEqual(16);
        });
      });
    } else {
      test("centers a dashed drop target of at most 560 by 320", async ({
        page,
      }) => {
        await withEmptyEdit(page, async () => {
          const main = page.getByRole("main", { name: "Edit" });
          const target = page.locator(".empty-session-target");
          await expect(target).toBeVisible();
          const box = await target.boundingBox();
          const mainBox = await main.boundingBox();
          if (!box || !mainBox) throw new Error("target is missing");
          expect(box.width).toBeLessThanOrEqual(560);
          expect(box.height).toBeLessThanOrEqual(320);
          const dx = box.x + box.width / 2 - (mainBox.x + mainBox.width / 2);
          const dy = box.y + box.height / 2 - (mainBox.y + mainBox.height / 2);
          expect(Math.abs(dx)).toBeLessThanOrEqual(4);
          expect(Math.abs(dy)).toBeLessThanOrEqual(4);
          await expect(target).toHaveCSS("border-top-style", "dashed");
          await expect(target).toHaveCSS("border-top-width", "2px");
          for (const kind of ["import", "record"]) {
            const tile = await main
              .locator(`.sys-start--${kind}`)
              .boundingBox();
            if (!tile) throw new Error("tile is missing");
            expect(tile.width).toBeCloseTo(160, 0);
            expect(tile.height).toBeCloseTo(96, 0);
          }
        });
      });
    }

    if (!vp.touch) {
      test("words the drop while audio is dragged over the target", async ({
        page,
      }) => {
        await withEmptyEdit(page, async () => {
          const target = page.locator(".empty-session-target");
          await expect(target).toBeVisible();
          await expect(target).not.toHaveAttribute("data-over", "true");
          await page.evaluate(() => {
            const wrap = document.querySelector(".empty-session-wrap");
            if (!wrap) throw new Error("no drop area");
            const transfer = new DataTransfer();
            for (const name of ["host.wav", "guest.wav"])
              transfer.items.add(new File([new Uint8Array(4)], name));
            wrap.dispatchEvent(
              new DragEvent("dragover", {
                dataTransfer: transfer,
                bubbles: true,
                cancelable: true,
              }),
            );
          });
          await expect(target).toHaveAttribute("data-over", "true");
          await expect(
            page.getByRole("button", { name: /Drop to add 2 files/ }),
          ).toBeVisible();
        });
      });
    }
  });
}

const LARGE_TEXT_VIEWPORTS = [
  { name: "320 by 568", width: 320, height: 568 },
  { name: "844 by 390", width: 844, height: 390 },
];

for (const vp of LARGE_TEXT_VIEWPORTS) {
  test.describe(`empty Edit stage at 200% text on ${vp.name}`, () => {
    test.use({
      viewport: { width: vp.width, height: vp.height },
      hasTouch: true,
      isMobile: true,
    });

    test("keeps the whole drop target reachable", async ({ page }) => {
      await withEmptyEdit(page, async () => {
        await page.addStyleTag({
          content: "html { font-size: 200% !important; }",
        });
        const main = page.getByRole("main", { name: "Edit" });
        await expect(main.locator(".sys-start--import")).toBeVisible();
        const reach = await page.evaluate(() => {
          const scrollerOf = (el: Element): HTMLElement | null => {
            for (let node = el.parentElement; node; node = node.parentElement) {
              const overflow = getComputedStyle(node).overflowY;
              if (overflow === "auto" || overflow === "scroll") return node;
            }
            return null;
          };
          const body = document.querySelector(".stage-frame-body");
          if (!body) throw new Error("no stage body");
          const result: Record<string, boolean> = {};
          for (const [name, selector] of [
            ["import", ".sys-start--import"],
            ["record", ".sys-start--record"],
            ["hint", ".empty-session-hint"],
          ] as const) {
            const el = document.querySelector(selector);
            if (!el) throw new Error(`no ${name}`);
            const scroller = scrollerOf(el);
            const frame = body.getBoundingClientRect();
            const view = scroller?.getBoundingClientRect() ?? frame;
            const top = Math.max(frame.top, view.top) - 1;
            const bottom = Math.min(frame.bottom, view.bottom) + 1;
            if (scroller) scroller.scrollTop = 0;
            const atTop = el.getBoundingClientRect().top >= top;
            if (scroller) scroller.scrollTop = scroller.scrollHeight;
            const atBottom = el.getBoundingClientRect().bottom <= bottom;
            result[name] = atTop && atBottom;
          }
          return result;
        });
        expect(reach).toEqual({ import: true, record: true, hint: true });
      });
    });
  });
}

const SHEET_STAGES = ["edit", "prepare", "deliver"] as const;

for (const vp of [
  { name: "phone", width: 390, height: 844, phone: true },
  { name: "iPad", width: 820, height: 1180, phone: false },
]) {
  test.describe(`bottom chrome with no tracks on ${vp.name}`, () => {
    test.use({
      viewport: { width: vp.width, height: vp.height },
      hasTouch: true,
      isMobile: vp.phone,
    });

    test("rests sheets, toasts and the jog on the tab bar or the screen edge", async ({
      page,
    }) => {
      await withEmptyEdit(page, async () => {
        for (const stage of SHEET_STAGES) {
          await goToStage(page, stage);
          await expect(page.locator(".stage-frame-player")).toHaveCount(0);
          const rest = await page.evaluate(() => {
            const probe = document.createElement("div");
            probe.style.cssText =
              "position:fixed;left:0;width:1px;height:1px;bottom:var(--frame-bottom-chrome)";
            document.body.append(probe);
            const bottom = probe.getBoundingClientRect().bottom;
            probe.remove();
            const tabs = document.querySelector(".stage-frame-tabs");
            return {
              bottom,
              limit: tabs
                ? tabs.getBoundingClientRect().top
                : window.innerHeight,
            };
          });
          expect(Math.abs(rest.bottom - rest.limit)).toBeLessThanOrEqual(1);
        }
      });
    });
  });
}
