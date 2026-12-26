import fs from "node:fs";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { openHistorySheet, openProject } from "./stageNav";

const LAYOUTS = [
  { name: "768x1024 touch", width: 768, height: 1024, touch: true },
  { name: "834x1112 touch", width: 834, height: 1112, touch: true },
  { name: "1024x500 mouse", width: 1024, height: 500, touch: false },
];

const PROOF_DIR = process.env.UI_PROOF_DIR;

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const copy = createRelocatedE2eProject("sharecut-e2e-history-toast-");
  projectPath = copy.projectPath;
  workspaceDir = copy.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

/** Controls whose visible part the toast crosses or takes the press from. */
function covered(history: Locator) {
  return history.evaluate((root) => {
    const card = document.querySelector(".ui-toast-region--app .ui-toast");
    if (!card) return ["no toast"];
    const toast = card.getBoundingClientRect();
    const controls = [
      ...root.querySelectorAll<HTMLElement>("button, input, a[href]"),
      ...document.querySelectorAll<HTMLElement>('[role="menuitem"]'),
    ].filter((el) => !el.matches(".command-palette-scrim"));
    return controls.flatMap((el) => {
      let { top, bottom, left, right } = el.getBoundingClientRect();
      // A menu panel is in the top layer: no ancestor clips it.
      const menu = el.closest("[popover]");
      for (
        let a = el.parentElement;
        a && a !== menu?.parentElement;
        a = a.parentElement
      ) {
        const style = getComputedStyle(a);
        const box = a.getBoundingClientRect();
        if (style.overflowX !== "visible") {
          left = Math.max(left, box.left);
          right = Math.min(right, box.right);
        }
        if (style.overflowY !== "visible") {
          top = Math.max(top, box.top);
          bottom = Math.min(bottom, box.bottom);
        }
      }
      // Scrolled out of the dialog's body: reached by scrolling, not covered.
      if (bottom - top < 1 || right - left < 1) return [];
      const name = el.getAttribute("aria-label") ?? el.textContent ?? "";
      const crosses =
        top < toast.bottom - 0.5 &&
        bottom > toast.top + 0.5 &&
        left < toast.right - 0.5 &&
        right > toast.left + 0.5;
      const hit = document.elementFromPoint(
        (left + right) / 2,
        (top + bottom) / 2,
      );
      return crosses || card.contains(hit) ? [name.trim()] : [];
    });
  });
}

async function proof(page: Page, name: string) {
  if (!PROOF_DIR) return;
  fs.mkdirSync(PROOF_DIR, { recursive: true });
  await page.screenshot({ path: path.join(PROOF_DIR, `${name}.png`) });
}

for (const { name, width, height, touch } of LAYOUTS) {
  test.describe(`A toast over History at ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: touch });

    test("stays pressable and covers none of the dialog's controls", async ({
      page,
    }) => {
      const press = (target: Locator) =>
        touch
          ? target.tap({ timeout: 5_000 })
          : target.click({ timeout: 5_000 });
      await openProject(page, projectPath);
      // One edit, so History has its earlier row and Undo can open the sheet.
      await postDocumentCommand(
        page,
        "e2e-history-toast",
        "AddChapter",
        { time: 5, title: "Intro" },
        projectPath,
      );
      const history = await openHistorySheet(page);
      const toast = page.locator(".ui-toast-region--app .ui-toast");
      const save = history.getByRole("button", { name: "Save a snapshot…" });
      const body = history.locator(".command-palette-body");
      const panel = history.locator(".command-palette-panel");
      const bottom = async () => {
        const box = (await panel.boundingBox())!;
        return Math.round(box.y + box.height);
      };
      await panel.evaluate((el) =>
        Promise.all(el.getAnimations().map((a) => a.finished)),
      );
      const resting = await bottom();

      for (const snapshot of ["one", "two"]) {
        await press(save);
        await history
          .getByRole("textbox", { name: "Snapshot name" })
          .fill(snapshot);
        await press(history.getByRole("button", { name: "Save", exact: true }));
        await expect(toast).toContainText(`Snapshot "${snapshot}" saved.`);
      }
      await expect.poll(() => covered(history), { timeout: 3_000 }).toEqual([]);
      await proof(page, `history-toast-${width}x${height}`);

      // The end of the list scrolls clear of the toast too.
      await body.evaluate((el) => el.scrollTo(0, el.scrollHeight));
      await expect.poll(() => covered(history), { timeout: 3_000 }).toEqual([]);

      const more = history.getByRole("button", {
        name: "More actions for one",
      });
      await press(more);
      await expect(page.getByRole("menuitem").first()).toBeVisible();
      await expect.poll(() => covered(history), { timeout: 3_000 }).toEqual([]);
      await proof(page, `history-toast-menu-${width}x${height}`);
      await page.keyboard.press("Escape");

      await press(save);
      await expect(
        history.getByRole("textbox", { name: "Snapshot name" }),
      ).toBeVisible();
      await expect.poll(() => covered(history), { timeout: 3_000 }).toEqual([]);

      await press(toast.getByRole("button", { name: "Dismiss" }));
      await expect(toast).toHaveCount(0);
      await press(history.getByRole("button", { name: "Cancel" }));
      // The room is given back when the toast goes.
      if (touch) await expect.poll(bottom).toBe(resting);
      await expect(page.locator('[style*="--toast-dialog-room"]')).toHaveCount(
        0,
      );
    });
  });
}
