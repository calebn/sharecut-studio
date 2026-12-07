import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";

const DECISION = {
  proposal_origin: "programmatic",
  boundary_intent: "programmatic",
  track_id: "reference",
  type: "remove",
  applied: false,
  review_required: true,
};

function queueProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    { ...DECISION, id: "a", start: 2, end: 3, reason: "guest:suggest" },
    {
      ...DECISION,
      id: "laugh",
      start: 10,
      end: 11,
      reason: "filler:acoustic:likely_laugh",
    },
  ];
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

function checkOnlyProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [];
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  fs.rmSync(
    path.join(copy.workspaceDir, "artifacts", "transcript_refine_status.json"),
    { force: true },
  );
  return copy;
}

const CHECKED_MEANS =
  "Checked means you read the words and they are right. It does not check the audio or how the cuts sound.";

const UNSURE_WORD = 15;

function groupProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    { ...DECISION, id: "um-1", start: 3.6, end: 3.8, reason: "filler:um" },
    { ...DECISION, id: "um-2", start: 6.25, end: 6.45, reason: "filler:um" },
    { ...DECISION, id: "um-3", start: 8.0, end: 8.2, reason: "filler:um" },
  ];
  data.editorial.edit_log = [];
  const track = data.transcripts.per_track.find(
    (t: { track_id: string }) => t.track_id === "reference",
  );
  track.words[UNSURE_WORD].confidence = 0.4;
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

function longProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = Array.from({ length: 14 }, (_, i) => ({
    ...DECISION,
    id: `long-${i}`,
    start: 1 + i * 1.5,
    end: 1.2 + i * 1.5,
    reason: "filler:um",
  }));
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

async function openQueue(page: Page, projectPath: string) {
  await openProject(page, projectPath, { stage: "review" });
  await openPanel(page, "queue");
  await expect(page.locator(".rv-stage")).toBeVisible();
}

const selectedRow = (page: Page) =>
  page.locator('.sys-queue-main[aria-current="true"]');

test("Keep, then Undo from the toast returns the row selected with focus on the stage", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      // Wait for the transcript check before Keep chooses the next row.
      await expect(
        page.getByRole("button", { name: "Checks, 1" }),
      ).toBeVisible();
      await page.locator(".sys-queue-main", { hasText: "0:02" }).click();
      await expect(selectedRow(page)).toContainText("0:02");
      await page
        .locator(".rv-stage")
        .getByRole("button", { name: "Keep", exact: true })
        .click();
      const toast = page.locator(".ui-toast-region--app");
      await expect(toast.getByText("Kept", { exact: true })).toBeVisible();
      await expect(
        page.getByRole("heading", {
          name: "Check the transcript before cutting",
        }),
      ).toBeVisible();
      await toast.getByRole("button", { name: /undo/i }).click();
      await expect(selectedRow(page)).toContainText("0:02");
      await expect(page.locator(".rv-stage")).toBeFocused();
    },
    undefined,
    queueProject,
  );
});

test("Lower on a laugh writes a lowered span into the clip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      await page.locator(".sys-queue-main", { hasText: "0:10" }).click();
      const stage = page.locator(".rv-stage");
      await stage.getByRole("button", { name: "Lower", exact: true }).click();
      await expect(
        page.locator(".ui-toast-region--app").getByText(/^Lower/),
      ).toBeVisible();
      const lowered = await page.evaluate(async (path) => {
        const url = `/api/project?path=${encodeURIComponent(path)}&phase=shell`;
        const { clips } = await (await fetch(url)).json();
        return (JSON.stringify(clips).match(/"gain_db":-?\d/g) ?? []).length;
      }, projectPath);
      expect(lowered).toBeGreaterThan(0);
    },
    undefined,
    queueProject,
  );
});

test("ArrowDown moves the selection to the next item and the legend says it is for later", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      const rows = page.locator(".rv-queue .sys-queue-main");
      await expect(rows.nth(1)).toBeAttached();
      await rows.first().click();
      await expect(rows.first()).toHaveAttribute("aria-current", "true");
      await expect(page.locator(".sys-decision-keys")).toContainText(
        "↓ for later",
      );
      await page.keyboard.press("ArrowDown");
      await expect(rows.nth(1)).toHaveAttribute("aria-current", "true");
      await expect(selectedRow(page)).toHaveCount(1);
    },
    undefined,
    queueProject,
  );
});

test("Cut all cuts the group's sure cuts at once, leaves the unsure one, and one Undo restores them", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      const fillers = page.getByRole("region", { name: "Fillers" });
      const rows = fillers.locator(".sys-queue-main");
      await expect(rows).toHaveCount(3);
      await expect(
        page
          .getByRole("region", { name: "Checks" })
          .getByText("Check the transcript before cutting", { exact: true }),
      ).toBeVisible();
      await fillers.getByRole("button", { name: "Cut all 2" }).click();
      await page.getByRole("button", { name: "Cut anyway" }).click();

      await expect(rows).toHaveCount(1);
      await expect(rows).toContainText("0:08");
      await expect(
        fillers.getByRole("button", { name: /^Cut all/ }),
      ).toHaveCount(0);

      await page
        .locator(".ui-toast-region--app")
        .getByRole("button", { name: /undo/i })
        .click();
      await expect(rows).toHaveCount(3);
      await expect(
        fillers.getByRole("button", { name: "Cut all 2" }),
      ).toBeVisible();
    },
    undefined,
    groupProject,
  );
});

test("a held Cut all says so, puts focus on Cut anyway, and Enter then cuts", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      const fillers = page.getByRole("region", { name: "Fillers" });
      const rows = fillers.locator(".sys-queue-main");
      await expect(rows).toHaveCount(3);
      await expect(
        page
          .getByRole("region", { name: "Checks" })
          .getByText("Check the transcript before cutting", { exact: true }),
      ).toBeVisible();
      await fillers.getByRole("button", { name: "Cut all 2" }).click();
      const toast = page.locator(".ui-toast-region--app");
      await expect(
        toast.getByText(
          "2 edits wait for the transcript check. Cut anyway, or check the transcript first.",
          { exact: true },
        ),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Cut anyway" }),
      ).toBeFocused();
      await expect(rows).toHaveCount(3);
      await page.keyboard.press("Enter");
      await expect(rows).toHaveCount(1);
    },
    undefined,
    groupProject,
  );
});

test.describe("long queue on a laptop", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("wheeling over the queue scrolls the queue and keeps the decision button on screen", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openQueue(page, projectPath);
        const rows = page.locator(".rv-queue .sys-queue-main");
        await expect(rows.nth(11)).toBeAttached();
        await rows.first().click();
        const primary = page
          .locator(".rv-stage .sys-decision")
          .getByRole("button", { name: /^(Cut|Looks right)/ })
          .first();
        await expect(primary).toBeVisible();
        const queueBox = await page.locator(".rv-queue").boundingBox();
        if (!queueBox) throw new Error("no queue box");
        await page.mouse.move(
          queueBox.x + queueBox.width / 2,
          Math.max(queueBox.y, 0) + 300,
        );
        await page.mouse.wheel(0, 900);
        await expect
          .poll(() => page.locator(".rv-queue").evaluate((el) => el.scrollTop))
          .toBeGreaterThan(0);
        await expect(async () => {
          const box = await primary.boundingBox();
          if (!box) throw new Error("no primary box");
          expect(box.y).toBeGreaterThanOrEqual(0);
          expect(box.y + box.height).toBeLessThanOrEqual(800);
        }).toPass({ timeout: 2000 });
      },
      undefined,
      longProject,
    );
  });

  test("arrowing down eight rows keeps the selected row on screen", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openQueue(page, projectPath);
        const rows = page.locator(".rv-queue .sys-queue-main");
        await expect(rows.nth(11)).toBeAttached();
        await rows.first().click();
        await expect(selectedRow(page)).toBeVisible();
        for (let press = 1; press <= 8; press += 1) {
          await page.keyboard.press("ArrowDown");
          await expect(selectedRow(page)).toHaveCount(1);
          await expect(async () => {
            const box = await selectedRow(page).boundingBox();
            if (!box) throw new Error("no selected row box");
            expect(box.y, `row after press ${press}`).toBeGreaterThanOrEqual(0);
            expect(
              box.y + box.height,
              `row after press ${press}`,
            ).toBeLessThanOrEqual(800);
          }).toPass({ timeout: 1000 });
        }
      },
      undefined,
      longProject,
    );
  });
});

test.describe("short landscape viewport", () => {
  test.use({ viewport: { width: 844, height: 390 } });

  test("the decision buttons stay reachable by wheel", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        await openQueue(page, projectPath);
        await page.locator(".rv-queue .sys-queue-main").first().click();
        const primary = page
          .locator(".rv-stage .sys-decision")
          .getByRole("button", { name: /^(Cut|Looks right)/ })
          .first();
        await expect(primary).toBeAttached();
        const card = await page.locator(".rv-card").boundingBox();
        if (!card) throw new Error("no card box");
        await page.mouse.move(card.x + card.width / 2, 200);
        let box = await primary.boundingBox();
        for (let step = 0; step < 60 && box; step += 1) {
          if (box.y >= 0 && box.y + box.height <= 390) break;
          const before = box.y;
          await page.mouse.wheel(0, box.y < 0 ? -80 : 80);
          await expect
            .poll(async () => (await primary.boundingBox())?.y ?? before, {
              timeout: 2000,
            })
            .not.toBe(before);
          box = await primary.boundingBox();
        }
        if (!box) throw new Error("no primary box");
        expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.y + box.height).toBeLessThanOrEqual(390);
      },
      undefined,
      longProject,
    );
  });
});

for (const [width, height] of [
  [1366, 768],
  [1280, 600],
  [1280, 500],
  [844, 390],
  [860, 500],
] as const) {
  test.describe(`${width}x${height} window`, () => {
    test.use({ viewport: { width, height } });

    test("the queue and card scroll apart, the verb stays in reach and the decision card is whole", async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openQueue(page, projectPath);
          await page.locator(".rv-queue .sys-queue-main").first().click();
          const overflow = (selector: string) =>
            page
              .locator(selector)
              .evaluate((el) => getComputedStyle(el).overflowY);
          expect(await overflow(".rv-card")).toBe("auto");
          expect(await overflow(".rv-queue")).toBe("auto");
          const queueBox = await page.locator(".rv-queue").boundingBox();
          const cardBox = await page.locator(".rv-card").boundingBox();
          if (!queueBox || !cardBox) throw new Error("no queue or card box");
          const split = queueBox.x + queueBox.width <= cardBox.x + 1;
          const decision = page.locator(".rv-stage .sys-decision");
          const whole = await decision.evaluate(
            (el) => el.getBoundingClientRect().height >= el.scrollHeight - 2,
          );
          expect(whole).toBe(true);
          const primary = (
            split ? decision : page.locator(".rv-stage .rv-card .sys-actions")
          )
            .getByRole("button", { name: /^(Cut|Looks right)/ })
            .first();
          if (split) await primary.scrollIntoViewIfNeeded();
          const box = await primary.boundingBox();
          if (!box) throw new Error("no primary box");
          expect(box.y).toBeGreaterThanOrEqual(0);
          expect(box.y + box.height).toBeLessThanOrEqual(height);
          expect(box.x + box.width).toBeLessThanOrEqual(width);
          await primary.click({ trial: true });
          if (!split) {
            expect(
              await page.locator(".rv-card").evaluate((el) => el.scrollTop),
            ).toBe(0);
            expect(
              await page.evaluate(
                () => document.documentElement.scrollWidth <= innerWidth,
              ),
            ).toBe(true);
          }
        },
        undefined,
        longProject,
      );
    });
  });
}

test("a Find more refused by the unchecked transcript says so plainly and Check the transcript opens the check", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.route("**/api/pipeline/run", async (route) => {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          headers: { "X-Sharecut-Error-Code": "transcript_refine_required" },
          body: JSON.stringify({
            detail:
              "Transcript refine is required. Run podcast-transcript-refine, then `podcast transcript refine-done`.",
          }),
        });
      });
      await openQueue(page, projectPath);
      await expect(
        page.getByRole("button", { name: "Checks, 1" }),
      ).toBeVisible();
      const findMore = page.getByRole("button", {
        name: "Find more",
        exact: true,
      });
      await expect(findMore).toBeEnabled();
      await findMore.click();
      await page
        .getByRole("dialog", { name: "Find more again?" })
        .getByRole("button", { name: "Find more", exact: true })
        .click();
      await page
        .getByRole("button", {
          name: "Details for Could not find more suggestions",
        })
        .click();
      await expect(
        page.getByText(
          "The transcript isn't checked yet. Check it, then try again.",
        ),
      ).toBeVisible();
      await expect(page.locator("body")).not.toContainText(
        /podcast-transcript|podcast transcript|use Commands and shortcuts|use the command palette/,
      );
      await expect(
        page.getByRole("button", { name: "Try again", exact: true }),
      ).toHaveCount(0);
      await page
        .getByRole("button", { name: "Check the transcript", exact: true })
        .click();
      await expect(
        page.getByRole("heading", {
          name: "Check the transcript before cutting",
        }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Mark as checked", exact: true }),
      ).toBeFocused();
    },
    undefined,
    queueProject,
  );
});

test("a gated Find more under the Suggestions filter still offers Check the transcript and opens the check", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.route("**/api/pipeline/run", async (route) => {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          headers: { "X-Sharecut-Error-Code": "transcript_refine_required" },
          body: JSON.stringify({
            detail:
              "Transcript refine is required. Run podcast-transcript-refine, then `podcast transcript refine-done`.",
          }),
        });
      });
      await openQueue(page, projectPath);
      await expect(
        page.getByRole("button", { name: "Checks, 1" }),
      ).toBeVisible();
      await page.getByRole("button", { name: /^Suggestions, / }).click();
      await expect(page.getByRole("region", { name: "Checks" })).toHaveCount(0);

      const findMore = page.getByRole("button", {
        name: "Find more",
        exact: true,
      });
      await expect(findMore).toBeEnabled();
      await findMore.click();
      await page
        .getByRole("dialog", { name: "Find more again?" })
        .getByRole("button", { name: "Find more", exact: true })
        .click();

      await page
        .getByRole("button", {
          name: "Details for Could not find more suggestions",
        })
        .click();
      await expect(
        page.getByText(
          "The transcript isn't checked yet. Check it, then try again.",
        ),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Try again", exact: true }),
      ).toHaveCount(0);

      await page
        .getByRole("button", { name: "Check the transcript", exact: true })
        .click();
      await expect(
        page.getByRole("heading", {
          name: "Check the transcript before cutting",
        }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Mark as checked", exact: true }),
      ).toBeVisible();
    },
    undefined,
    queueProject,
  );
});

test.describe("a check-only queue", () => {
  test.describe("on a laptop", () => {
    test.use({ viewport: { width: 1280, height: 800 } });

    test("says All decided once, Checked in the row and toast, and what checked means", async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openQueue(page, projectPath);
          const card = page.locator(".rv-stage .rv-card");
          await expect(card.getByText(CHECKED_MEANS)).toBeVisible();
          await expect(page.locator(".sys-decision-keys")).toContainText(
            "\u2193 for later",
          );
          await expect(page.locator(".sys-decision-keys")).not.toContainText(
            "Tab",
          );
          await card
            .getByRole("button", { name: "Mark as checked", exact: true })
            .click();
          await expect(page.locator(".rv-progress")).toHaveText("All decided");
          await expect(
            page.getByText("All decided", { exact: true }),
          ).toHaveCount(1);
          await expect(page.getByText("Nothing to decide")).toHaveCount(1);
          await expect(
            page.locator(".ui-toast-region--app .ui-toast"),
          ).toContainText("Checked");
          await page.getByRole("button", { name: /^Decided/ }).click();
          await expect(
            page.locator(".rv-group[aria-label=Decided]"),
          ).toContainText("Checked");
        },
        undefined,
        checkOnlyProject,
      );
    });
  });

  test.describe("on a phone", () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });

    test("the queue button reads All decided after Mark as checked", async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openQueue(page, projectPath);
          const pill = page
            .locator(".rv-phone-top")
            .getByRole("button", { name: /^\d+ of \d+$|^All decided$/ });
          await expect(pill).toHaveText("1 of 1");
          await expect(page.getByText(CHECKED_MEANS)).toBeVisible();
          await page
            .getByRole("button", { name: "Mark as checked", exact: true })
            .click();
          await expect(pill).toHaveText("All decided");
          await expect(page.getByText("Nothing to decide")).toHaveCount(1);
          await pill.click();
          const sheet = page.getByRole("dialog", { name: "Review queue" });
          await expect(sheet).toBeVisible();
          await expect(sheet.getByText("Nothing to decide")).toBeVisible();
          await expectSurfaceAxeClean(page, '[role="dialog"]');
        },
        undefined,
        checkOnlyProject,
      );
    });
  });
});

test.describe("the card Review opens on", () => {
  const CHECK_TITLE = "Check the transcript before cutting";

  async function holdStatus(page: Page) {
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/transcript/refine/status**", async (route) => {
      await gate;
      await route.continue();
    });
    return release;
  }

  test("moves to a Check that arrives after the suggestions", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const release = await holdStatus(page);
        await openQueue(page, projectPath);
        await expect(selectedRow(page)).toHaveCount(1);
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(0);
        release();
        await expect(
          page.locator(".rv-stage").getByRole("heading", { name: CHECK_TITLE }),
        ).toBeVisible();
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(1);
        await expect(selectedRow(page)).toHaveCount(0);
      },
      undefined,
      queueProject,
    );
  });

  test("keeps a row picked before the Check arrives", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        const release = await holdStatus(page);
        await openQueue(page, projectPath);
        await page.locator(".sys-queue-main", { hasText: "0:02" }).click();
        await expect(selectedRow(page)).toContainText("0:02");
        release();
        await expect(
          page.getByRole("button", { name: "Checks, 1" }),
        ).toBeVisible();
        await expect(selectedRow(page)).toContainText("0:02");
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(0);
      },
      undefined,
      queueProject,
    );
  });

  test("keeps the opening card after B before the Check arrives", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const release = await holdStatus(page);
        await openQueue(page, projectPath);
        await expect(selectedRow(page)).toHaveCount(1);
        await page.locator(".rv-stage").focus();
        await page.keyboard.press("b");
        release();
        await expect(
          page.getByRole("button", { name: "Checks, 1" }),
        ).toBeVisible();
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(0);
        await expect(selectedRow(page)).toHaveCount(1);
      },
      undefined,
      queueProject,
    );
  });

  test("renders an unselected Check row visually distinct from a selected Check row", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openQueue(page, projectPath);
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(1);
        const checkStyle = () =>
          page.locator(".rv-check").evaluate((el) => {
            const status = el.querySelector<HTMLElement>(".sys-status");
            const elStyle = getComputedStyle(el);
            const statusStyle = status ? getComputedStyle(status) : null;
            return {
              selected: el.hasAttribute("data-selected"),
              wrapBg: elStyle.backgroundColor,
              wrapShadow: elStyle.boxShadow,
              statusBg: statusStyle?.backgroundColor ?? "",
              statusBorderLeft: statusStyle?.borderLeftColor ?? "",
            };
          });
        const selected = await checkStyle();
        expect(selected.selected).toBe(true);

        await page.locator(".sys-queue-main", { hasText: "0:02" }).click();
        await expect(page.locator(".rv-check[data-selected]")).toHaveCount(0);
        const unselected = await checkStyle();
        expect(unselected.selected).toBe(false);
        expect(unselected.statusBg).not.toBe(selected.wrapBg);
        expect(unselected.statusBorderLeft).not.toBe(selected.statusBorderLeft);
        expect(unselected.wrapShadow).not.toBe(selected.wrapShadow);
      },
      undefined,
      queueProject,
    );
  });

  test.describe("on a phone", () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });

    test("the queue button reads 1 of 3 once the Check arrives", async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          const release = await holdStatus(page);
          await openQueue(page, projectPath);
          const pill = page
            .locator(".rv-phone-top")
            .getByRole("button", { name: /^\d+ of \d+$/ });
          await expect(pill).toBeVisible();
          release();
          await expect(pill).toHaveText("1 of 3");
          await expect(
            page
              .locator(".rv-stage")
              .getByRole("heading", { name: CHECK_TITLE }),
          ).toBeVisible();
        },
        undefined,
        queueProject,
      );
    });
  });
});
