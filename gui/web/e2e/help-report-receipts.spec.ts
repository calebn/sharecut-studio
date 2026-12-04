import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { press } from "./guestLink";
import { openHostProject } from "./overlayReachability";
import { projectMenuButton } from "./stageNav";

const SUPPORT_REF = "R-7K9M-2P4Q";
const STATUS_URL = "https://relay.example.test/api/reports/opaque-e2e-1";
const ISSUE_URL = "https://github.com/calebn/sharecut-studio/issues/9042";

async function mockDiagnosticsReceiptFlow(
  page: Page,
  state: { status: "queued" | "published"; issueUrl: string | null },
) {
  await page.route("**/api/diagnostics", async (route) => {
    await route.fulfill({
      json: {
        report_available: true,
        support_url: "https://github.com/calebn/sharecut-studio/issues",
        privacy_url: "https://example.test/privacy",
        repository_url: "https://github.com/calebn/sharecut-studio",
        release_manifest_url: null,
      },
    });
  });
  await page.route("**/api/diagnostics/bundle", async (route) => {
    await route.fulfill({
      json: {
        path: "/tmp/sharecut-diagnostics-20261204T000000Z-e2e001.zip",
        filename: "sharecut-diagnostics-20261204T000000Z-e2e001.zip",
        support_url: "https://github.com/calebn/sharecut-studio/issues",
        size_bytes: 2048,
        files: ["report.json", "README.txt"],
        app_version: "1.0.0",
        created_at: "2026-12-04T00:00:00Z",
      },
    });
  });
  await page.route("**/api/diagnostics/submit", async (route) => {
    await route.fulfill({
      json: {
        status: "queued",
        status_url: STATUS_URL,
        support_reference: SUPPORT_REF,
        issue_url: null,
      },
    });
  });
  await page.route("**/api/diagnostics/report-status*", async (route) => {
    await route.fulfill({
      json: {
        status: state.status,
        issue_url: state.issueUrl,
        support_reference: SUPPORT_REF,
      },
    });
  });
}

async function openHelpReportDialog(page: Page, touch: boolean) {
  await openHostProject(page);
  await press(projectMenuButton(page), touch);
  const menu = page.getByRole("menu", { name: "Project menu" });
  await press(menu.getByRole("menuitem", { name: "Help", exact: true }), touch);
  const helpDialog = page.getByRole("dialog", { name: "Help" });
  await press(
    helpDialog.getByRole("button", { name: "Report a problem" }),
    touch,
  );
  const report = page.getByRole("dialog", { name: "Export diagnostics" });
  await expect(report).toBeVisible();
  return report;
}

test.describe("Help report receipts (desktop keyboard)", () => {
  test.use({
    viewport: { width: 1280, height: 800 },
    hasTouch: false,
    permissions: ["clipboard-read", "clipboard-write"],
  });

  test("shows receipt, copies reference via keyboard, and retains it after publication", async ({
    page,
  }) => {
    const relayState: {
      status: "queued" | "published";
      issueUrl: string | null;
    } = {
      status: "queued",
      issueUrl: null,
    };
    await mockDiagnosticsReceiptFlow(page, relayState);

    const report = await openHelpReportDialog(page, false);
    const exportBtn = report.getByRole("button", {
      name: "Export",
      exact: true,
    });
    await expect(exportBtn).toBeFocused();
    await page.keyboard.press("Enter");

    const desc = report.getByLabel("Describe the problem");
    await expect(desc).toBeVisible();
    await desc.fill("Export stops after adding second speaker track");
    await report.getByRole("checkbox").check();
    await report.getByRole("button", { name: "Submit report" }).click();

    await expect(
      report.getByText(/Report received\. Waiting to publish\./),
    ).toBeVisible();
    await expect(report.getByText(SUPPORT_REF)).toBeVisible();

    const copyRefBtn = report.getByRole("button", { name: "Copy reference" });
    await copyRefBtn.focus();
    await expect(copyRefBtn).toBeFocused();
    await page.keyboard.press("Enter");

    await expect(report.getByText("Reference copied.")).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      SUPPORT_REF,
    );

    // Anchored desktop Help speaks through the shell status region, not inside the dialog.
    const shellStatuses = page.locator('[role="status"]').filter({
      hasText: "Reference copied.",
    });
    await expect(shellStatuses).toHaveCount(1);
    await expect(
      report
        .locator('[role="status"]')
        .filter({ hasText: "Reference copied." }),
    ).toHaveCount(0);
    await expectPageAxeClean(page, '[role="dialog"]');

    // Transition relay status to published (picked up on next 5s poll).
    relayState.status = "published";
    relayState.issueUrl = ISSUE_URL;

    await expect(report.getByText(/Report published\./)).toBeVisible({
      timeout: 10_000,
    });
    await expect(report.getByText(SUPPORT_REF)).toBeVisible();
    await expect(
      report.getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
    await expect(
      report.getByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", ISSUE_URL);

    const copyIssueBtn = report.getByRole("button", {
      name: "Copy issue link",
    });
    await copyIssueBtn.focus();
    await page.keyboard.press("Enter");
    await expect(report.getByText("Issue link copied.")).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      ISSUE_URL,
    );
    await expectPageAxeClean(page, '[role="dialog"]');
  });
});

test.describe("Help report receipts (phone touch)", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });

  test("taps Copy reference and Copy issue link with 44px touch targets and clean axe", async ({
    page,
  }) => {
    const relayState: {
      status: "queued" | "published";
      issueUrl: string | null;
    } = {
      status: "queued",
      issueUrl: null,
    };
    await mockDiagnosticsReceiptFlow(page, relayState);

    const report = await openHelpReportDialog(page, true);
    await report.getByRole("button", { name: "Export", exact: true }).tap();
    await report
      .getByLabel("Describe the problem")
      .fill("Touch sheet receipt verification");
    await report.getByRole("checkbox").tap();
    await report.getByRole("button", { name: "Submit report" }).tap();

    await expect(
      report.getByText(/Report received\. Waiting to publish\./),
    ).toBeVisible();
    const copyRefBtn = report.getByRole("button", { name: "Copy reference" });
    await expect(copyRefBtn).toBeVisible();
    const refBox = await copyRefBtn.boundingBox();
    expect(refBox).not.toBeNull();
    expect(refBox!.height).toBeGreaterThanOrEqual(43.5);

    await copyRefBtn.tap();
    await expect(report.locator("p.share-dialog-status")).toHaveText(
      "Reference copied.",
    );
    await expect(
      report
        .locator('[role="status"]')
        .filter({ hasText: "Reference copied." }),
    ).toHaveCount(1);
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      SUPPORT_REF,
    );
    await expectPageAxeClean(page, '[role="dialog"]');

    relayState.status = "published";
    relayState.issueUrl = ISSUE_URL;

    await expect(report.getByText(/Report published\./)).toBeVisible({
      timeout: 10_000,
    });
    const copyIssueBtn = report.getByRole("button", {
      name: "Copy issue link",
    });
    await expect(copyIssueBtn).toBeVisible();
    const issueBox = await copyIssueBtn.boundingBox();
    expect(issueBox).not.toBeNull();
    expect(issueBox!.height).toBeGreaterThanOrEqual(43.5);

    await copyIssueBtn.tap();
    await expect(report.locator("p.share-dialog-status")).toHaveText(
      "Issue link copied.",
    );
    await expect(
      report
        .locator('[role="status"]')
        .filter({ hasText: "Issue link copied." }),
    ).toHaveCount(1);
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      ISSUE_URL,
    );
    await expectPageAxeClean(page, '[role="dialog"]');
  });
});
