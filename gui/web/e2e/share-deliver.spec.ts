import { expect, type Locator, type Page, test } from "@playwright/test";
import { deferred } from "../src/test/deferred";
import { expectPageAxeClean } from "./axe";
import { hostList } from "./guestLink";
import { createRecordRoom } from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { createReviewShare, exportEpisode } from "./shareNavigation";
import {
  deliverPage,
  goToStage,
  openDeliverOutput,
  openProject,
  openProjectDialog,
} from "./stageNav";

// Matches TUNNEL_STATUS_POLL_MS in src/stage/hosts/useTunnelStatus.ts.
const TUNNEL_POLL_MS = 5_000;

test.use({
  viewport: { width: 1280, height: 900 },
  permissions: ["clipboard-read", "clipboard-write"],
});

/** The Invite sheet, opened from the header's Invite on `stage`. */
async function openInvite(
  page: Page,
  projectPath: string,
  stage: "edit" | "deliver" = "edit",
): Promise<Locator> {
  await openProject(page, projectPath);
  await goToStage(page, stage);
  await openProjectDialog(page, "share");
  const sheet = page.getByRole("dialog", { name: "Invite" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByText("Looking for your links…")).toBeHidden();
  return sheet;
}

/** The Listen link region on Deliver. */
async function openListen(page: Page, projectPath: string): Promise<Locator> {
  await openProject(page, projectPath);
  await goToStage(page, "deliver");
  await openDeliverOutput(page, "Listen link");
  const region = deliverPage(page).getByRole("region", {
    name: "Listen link",
  });
  await expect(region).toBeVisible();
  await expect(region.getByText("Looking for your links…")).toBeHidden();
  return region;
}

const clipboard = (page: Page) =>
  page.evaluate(() => navigator.clipboard.readText());

function tunnel(state: string, extra: Record<string, unknown> = {}) {
  return {
    state,
    reason: null,
    reason_kind: null,
    relay_host: "relay.example.test",
    public_base_url: "https://share.example.test",
    share_count: 1,
    retry_at: null,
    ...extra,
  };
}

test.describe("Invite sheet", () => {
  test("Copy on the ready row makes the link and copies it, and Copy on its row copies it again", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await expect(
        sheet.getByRole("heading", { name: "Review links" }),
      ).toBeVisible();
      await expect(
        sheet.getByRole("button", { name: /^Commenter/ }),
      ).toHaveAttribute("aria-pressed", "true");
      expect(await hostList(page, projectPath)).toEqual([]);

      await sheet
        .getByRole("button", { name: "Copy new Commenter link" })
        .click();
      await expect(
        sheet.getByRole("button", { name: "Copied Commenter link" }),
      ).toBeVisible();
      const made = (await hostList(page, projectPath)).find(
        (r) => r.docs_role === "commenter",
      );
      expect(made?.mcp_url).toBeNull();
      expect(made?.follow_latest).toBe(true);
      expect(await clipboard(page)).toBe(made?.url);

      await page.evaluate(() => navigator.clipboard.writeText("elsewhere"));
      await sheet.getByRole("button", { name: "Copy Commenter link" }).click();
      expect(await clipboard(page)).toBe(made?.url);
      await expectPageAxeClean(page, '[role="dialog"]');
    });
  });

  test("the first Copy reads Making link… at once, ignores a second press, and ends Copied", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      let creates = 0;
      const allowCreate = deferred();
      await page.route("**/api/shares", async (route) => {
        if (route.request().method() !== "POST") return route.fallback();
        creates += 1;
        await allowCreate.promise;
        await route.fallback();
      });
      try {
        await sheet
          .getByRole("button", { name: "Copy new Commenter link" })
          .click();
        const making = sheet.getByRole("button", {
          name: "Making link… new Commenter link",
        });
        await expect(making).toBeVisible();
        await expect(making).toHaveAttribute("aria-disabled", "true");
        await expect(making).toBeFocused();
        await expect.poll(() => creates).toBe(1);
        await making.click({ force: true });
        await page.keyboard.press("Enter");
      } finally {
        allowCreate.resolve();
      }
      await expect(
        sheet.getByRole("button", { name: "Copied Commenter link" }),
      ).toBeVisible();
      expect(creates).toBe(1);
      expect(
        (await hostList(page, projectPath)).filter(
          (r) => r.docs_role === "commenter",
        ),
      ).toHaveLength(1);
    });
  });

  test("Copy on a row says so when the browser refuses the copy", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await sheet
        .getByRole("button", { name: "Copy new Commenter link" })
        .click();
      await expect(
        sheet.getByRole("button", { name: "Copied Commenter link" }),
      ).toBeVisible();
      await sheet
        .getByRole("button", { name: "Copied Commenter link" })
        .evaluate((button) => {
          Object.defineProperty(navigator.clipboard, "writeText", {
            configurable: true,
            value: () => Promise.reject(new Error("NotAllowedError")),
          });
          (button as HTMLButtonElement).click();
        });
      await expect(sheet.locator(".inv-feedback")).toContainText(
        "would not copy",
      );
      await expect(sheet.locator(".inv-feedback")).not.toContainText(
        "and copied",
      );
      const labels = await sheet
        .getByRole("button")
        .evaluateAll((buttons) =>
          buttons.map((button) => button.getAttribute("aria-label")),
        );
      expect(labels).not.toContain("Copied Commenter link");
      expect(labels).toContain("Press Ctrl+C Commenter link");
    });
  });

  test("the role, AI assistants and pin choices reach the link", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await sheet.getByRole("button", { name: /^Editor/ }).click();
      await sheet
        .getByRole("button", { name: "More for new Editor link" })
        .click();
      await page
        .getByRole("menuitemradio", { name: "Allow AI assistants" })
        .click();
      await sheet
        .getByRole("button", { name: "Pin to this version" })
        .first()
        .click();
      await sheet.getByRole("button", { name: "Copy new Editor link" }).click();
      await expect(
        sheet
          .getByRole("button", { name: "Copy Editor link" })
          .or(sheet.getByRole("button", { name: "Copied Editor link" })),
      ).toBeVisible();
      const made = (await hostList(page, projectPath)).find(
        (r) => r.docs_role === "editor",
      );
      expect(made?.mcp_url).toBeTruthy();
      expect(made?.follow_latest).toBe(false);
      await sheet.getByRole("button", { name: "More for Editor link" }).click();
      const assistantItem = page.getByRole("menuitem", {
        name: "Copy assistant link",
      });
      await expect(assistantItem).toHaveAttribute("data-tip", "MCP URL");
      await expect(assistantItem).toContainText("MCP URL for an AI assistant");
      await assistantItem.click();
      expect(await clipboard(page)).toBe(made?.mcp_url);
    });
  });

  test("online sharing shows each state, and a link only this network can open says so", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await createReviewShare(page, projectPath, "commenter");
      let current = tunnel("off");
      await page.route("**/api/tunnel/status", (route) =>
        route.fulfill({ json: current }),
      );
      const sheet = await openInvite(page, projectPath);
      await expect(sheet.getByText("Online sharing is off")).toBeVisible();
      const globe = sheet.getByRole("button", { name: "Only on this network" });
      await globe.click();
      await expect(
        sheet.getByText(/Only people on this network can open it/),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(sheet).toBeVisible();

      current = tunnel("online");
      await expect(sheet.getByText("Guests can open your links")).toBeVisible();

      current = tunnel("reconnecting", {
        reason_kind: "network",
        retry_at: Date.now() / 1000 + 30,
      });
      await expect(sheet.getByText(/^Reconnecting…/)).toBeVisible();

      current = tunnel("offline", { reason_kind: "auth" });
      await expect(sheet.getByText(/^Not reachable online/)).toBeVisible();
      await sheet.getByText("How to fix").click();
      await expect(
        sheet.getByRole("link", { name: /Online sharing guide/ }),
      ).toBeVisible();
      await expectPageAxeClean(page, '[role="dialog"]');
    });
  });

  test("polls online sharing only while the sheet or Deliver shows", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      let polls = 0;
      await page.route("**/api/tunnel/status", (route) => {
        polls += 1;
        return route.fulfill({ json: tunnel("online") });
      });
      await page.route("**/api/test-barrier", (route) =>
        route.fulfill({ json: {} }),
      );
      const settled = () => page.evaluate(() => fetch("/api/test-barrier"));
      await page.clock.install();
      const sheet = await openInvite(page, projectPath);
      await expect(sheet.getByText("Guests can open your links")).toBeVisible();
      await page.clock.pauseAt(Date.now() + 1_000);
      await settled();
      const shown = polls;
      await page.clock.runFor(TUNNEL_POLL_MS);
      await settled();
      expect(polls).toBe(shown + 1);
      await page.clock.resume();
      await page.keyboard.press("Escape");
      await expect(sheet).toBeHidden();
      await settled();
      const left = polls;
      await page.clock.runFor(2 * TUNNEL_POLL_MS + 100);
      await settled();
      expect(polls).toBe(left);
    });
  });

  for (const refusal of ["no_mix", "stale_mix"] as const) {
    test(`a ${refusal} refusal offers Refresh mix, then makes the link once`, async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const sheet = await openInvite(page, projectPath);
        let refuse = true;
        await page.route("**/api/shares", async (route) => {
          if (route.request().method() === "POST" && refuse) {
            await route.fulfill({
              status: 409,
              headers: { "X-Sharecut-Error-Code": refusal },
              json: {
                detail: "premix.wav is stale; render-preview provenance",
              },
            });
            return;
          }
          await route.fallback();
        });
        await sheet
          .getByRole("button", { name: "Copy new Commenter link" })
          .click();
        await expect(sheet.getByRole("alert")).toContainText(
          refusal === "no_mix"
            ? "This project has no mix yet. Refresh the mix to create the link."
            : "The mix preview is out of date. Refresh it before creating a review link.",
        );
        await expect(sheet).not.toContainText("premix.wav");
        expect(await hostList(page, projectPath)).toEqual([]);

        refuse = false;
        await sheet.getByRole("button", { name: "Refresh mix" }).click();
        await expect(
          sheet
            .getByRole("button", { name: "Copy Commenter link" })
            .or(sheet.getByRole("button", { name: "Copied Commenter link" })),
        ).toBeVisible({ timeout: 60_000 });
        expect(await hostList(page, projectPath)).toHaveLength(1);
        await expect(
          sheet.getByRole("button", { name: "Refresh mix" }),
        ).toBeHidden();
      });
    });
  }

  test("a stale_master refusal asks for a new master and offers no Refresh mix", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await page.route("**/api/shares", async (route) => {
        if (route.request().method() === "POST") {
          await route.fulfill({
            status: 409,
            headers: { "X-Sharecut-Error-Code": "stale_master" },
            json: { detail: "master_loudness provenance mismatch" },
          });
          return;
        }
        await route.fallback();
      });
      await sheet
        .getByRole("button", { name: "Copy new Commenter link" })
        .click();
      await expect(sheet.getByRole("alert")).toHaveText(
        "The mastered mix is out of date. Export a new master before creating a review link.",
      );
      await expect(
        sheet.getByRole("button", { name: "Refresh mix" }),
      ).toHaveCount(0);
      await expect(sheet).not.toContainText("master_loudness");
    });
  });

  test("record links: create and copy the guest link", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await sheet.getByRole("button", { name: "Create record links" }).click();
      await expect(
        sheet.getByText("Guest link", { exact: true }),
      ).toBeVisible();
      await expect(
        sheet.getByText("Producer link", { exact: true }),
      ).toBeVisible();
      const room = (await hostList(page, projectPath)).find(
        (r) => r.session_id && r.docs_role === null,
      );
      expect(room).toBeTruthy();
    });
  });

  test("a room made elsewhere is listed under Record links", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await createRecordRoom(page, projectPath);
      const sheet = await openInvite(page, projectPath);
      await expect(
        sheet.getByRole("heading", { name: "Record links" }),
      ).toBeVisible();
      await expect(
        sheet.getByText("Record room", { exact: true }),
      ).toBeVisible();
    });
  });

  const settle = (page: Page) =>
    page.evaluate(() => new Promise((r) => setTimeout(r, 100)));

  /** Presses Copy on a new Commenter link, closes the sheet while the mint is held, then lets the mint through. */
  async function closeMidMint(page: Page, sheet: Locator) {
    const pageErrors: Error[] = [];
    page.on("pageerror", (err) => pageErrors.push(err));
    let creates = 0;
    const allowCreate = deferred();
    await page.route("**/api/shares", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      creates += 1;
      await allowCreate.promise;
      await route.fallback();
    });
    await sheet
      .getByRole("button", { name: "Copy new Commenter link" })
      .click();
    await expect.poll(() => creates).toBe(1);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "Invite" })).toBeHidden();
    allowCreate.resolve();
    return pageErrors;
  }

  test("a link made after the sheet closed says it was not copied and offers Open Invite", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await page.evaluate(() => navigator.clipboard.writeText("elsewhere"));
      const pageErrors = await closeMidMint(page, sheet);
      const toast = page.locator(".ui-toast-region--app .ui-toast");
      await expect(toast).toContainText("Review link created but not copied");
      expect(await clipboard(page)).toBe("elsewhere");
      await toast.getByRole("button", { name: "Open Invite" }).click();
      const reopened = page.getByRole("dialog", { name: "Invite" });
      await expect(reopened).toBeVisible();
      const made = (await hostList(page, projectPath)).find(
        (r) => r.docs_role === "commenter",
      );
      expect(made?.url).toBeTruthy();
      await reopened
        .getByRole("button", { name: "Copy Commenter link" })
        .click();
      await expect.poll(() => clipboard(page)).toBe(made?.url);
      await settle(page);
      expect(pageErrors).toEqual([]);
    });
  });

  test("a denied clipboard raises no page error when the sheet closes mid-mint", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const sheet = await openInvite(page, projectPath);
      await page.evaluate(() => navigator.clipboard.writeText("elsewhere"));
      await page.context().clearPermissions();
      const pageErrors = await closeMidMint(page, sheet);
      await expect(
        page.locator(".ui-toast-region--app .ui-toast"),
      ).toContainText("Review link created but not copied");
      await settle(page);
      expect(pageErrors).toEqual([]);
      await page
        .context()
        .grantPermissions(["clipboard-read", "clipboard-write"]);
      expect(await clipboard(page)).toBe("elsewhere");
    });
  });

  test("the header Invite opens in Edit and Deliver, and Escape returns focus to it", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      for (const stage of ["edit", "deliver"] as const) {
        await goToStage(page, stage);
        const invite = page
          .locator(".stage-frame-header")
          .getByRole("button", { name: "Invite", exact: true });
        await invite.click();
        const sheet = page.getByRole("dialog", { name: "Invite" });
        await expect(sheet).toBeVisible();
        await expect(
          sheet.getByRole("heading", { name: "Listen link" }),
        ).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(sheet).toBeHidden();
        await expect(invite).toBeFocused();
      }
    });
  });
});

test.describe("Listen link on Deliver", () => {
  test("Make link makes the listen link once, and Copy copies it", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await exportEpisode(page, projectPath);
      const region = await openListen(page, projectPath);
      expect(await hostList(page, projectPath)).toEqual([]);
      await region
        .getByRole("button", { name: "Make link to the episode" })
        .click();
      await expect(
        region.getByRole("button", { name: /^Copied .*link/ }),
      ).toBeVisible();
      const [made] = await hostList(page, projectPath);
      expect(made.docs_role).toBe("viewer");
      expect(made.mcp_url).toBeNull();
      expect(made.follow_latest).toBe(false);
      expect(await clipboard(page)).toBe(made.url);

      await page.evaluate(() => navigator.clipboard.writeText("elsewhere"));
      await region.getByRole("button", { name: /^Copy .*link/ }).click();
      expect(await clipboard(page)).toBe(made.url);
      expect(await hostList(page, projectPath)).toHaveLength(1);
      await expectPageAxeClean(page, ".dv-stage");
    });
  });

  test("Export is the only primary button, and the Listen link has its own bench", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openListen(page, projectPath);
      await expect(
        deliverPage(page).getByRole("button", { name: "Share a listen link" }),
      ).toHaveCount(0);
      await expect(
        deliverPage(page).getByRole("region", { name: "Share" }),
      ).toHaveCount(0);
      await expect(
        deliverPage(page).locator("button.ui-control.primary"),
      ).toHaveCount(1);
    });
  });
});
