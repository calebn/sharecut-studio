import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { press } from "./guestLink";
import { openHostProject } from "./overlayReachability";
import { projectMenuButton } from "./stageNav";

const SUPPORT_REF = "R-7K9M-2P4Q";
const STATUS_URL = "https://relay.example.test/api/reports/opaque-outbox-1";
const ISSUE_URL = "https://github.com/calebn/sharecut-studio/issues/9524";

type MockOutboxEntry = {
  id: string;
  state:
    | "saved"
    | "sending"
    | "received"
    | "published"
    | "uncertain"
    | "needs_attention"
    | "expired"
    | "cancelled";
  queued_at: string;
  expires_at: string;
  updated_at: string;
  app_version: string;
  bundle_size_bytes: number;
  attempts: number;
  has_local_payload: boolean;
  cancelled_in_flight: boolean;
  can_retry: boolean;
  can_cancel: boolean;
  can_discard_local: boolean;
  can_delete: boolean;
  last_error_code: string | null;
  support_reference: string | null;
  status_url: string | null;
  report_status: string | null;
  issue_url: string | null;
  accepted_at: string | null;
  receipt_expires_at: string | null;
};

async function mockOfflineOutboxFlow(
  page: Page,
  state: { entries: MockOutboxEntry[]; onListPoll?: () => void },
) {
  const pendingCount = () =>
    state.entries.filter((e) =>
      ["saved", "sending", "uncertain"].includes(e.state),
    ).length;

  await page.route("**/api/diagnostics", async (route) => {
    await route.fulfill({
      json: {
        report_available: true,
        pending_reports_count: pendingCount(),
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
        path: "/tmp/sharecut-diagnostics-20261204T000000Z-e2e002.zip",
        filename: "sharecut-diagnostics-20261204T000000Z-e2e002.zip",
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
      status: 502,
      headers: { "X-Sharecut-Error-Code": "report_relay_unavailable" },
      json: { detail: "report relay unavailable" },
    });
  });
  await page.route("**/api/diagnostics/outbox", async (route) => {
    const method = route.request().method();
    if (method === "GET") {
      state.onListPoll?.();
      await route.fulfill({
        json: {
          entries: state.entries,
          pending_count: pendingCount(),
        },
      });
      return;
    }
    if (method === "POST") {
      const id = `outbox-00000000000000000000000${state.entries.length + 1}`;
      const created: MockOutboxEntry = {
        id,
        state: "saved",
        queued_at: "2026-12-04T00:00:00Z",
        expires_at: "2026-12-11T00:00:00Z",
        updated_at: "2026-12-04T00:00:00Z",
        app_version: "1.0.0",
        bundle_size_bytes: 2048,
        attempts: 0,
        has_local_payload: true,
        cancelled_in_flight: false,
        can_retry: true,
        can_cancel: true,
        can_discard_local: false,
        can_delete: false,
        last_error_code: null,
        support_reference: null,
        status_url: null,
        report_status: null,
        issue_url: null,
        accepted_at: null,
        receipt_expires_at: null,
      };
      state.entries = [created, ...state.entries];
      await route.fulfill({ json: created });
      return;
    }
    await route.fallback();
  });
  await page.route("**/api/diagnostics/outbox/*/cancel", async (route) => {
    const url = route.request().url();
    const match = url.match(/\/outbox\/([^/]+)\/cancel$/);
    const id = match?.[1];
    state.entries = state.entries.map((entry) =>
      entry.id === id
        ? {
            ...entry,
            state: "cancelled",
            has_local_payload: false,
            can_retry: false,
            can_cancel: false,
            can_delete: true,
          }
        : entry,
    );
    const updated = state.entries.find((e) => e.id === id);
    await route.fulfill({ json: updated });
  });
}

async function openHelpMenu(page: Page, touch: boolean) {
  await press(projectMenuButton(page), touch);
  const menu = page.getByRole("menu", { name: "Project menu" });
  await press(menu.getByRole("menuitem", { name: "Help", exact: true }), touch);
  const helpDialog = page.getByRole("dialog", { name: "Help" });
  await expect(helpDialog).toBeVisible();
  return helpDialog;
}

test.describe("Help offline outbox (desktop keyboard)", () => {
  test.use({
    viewport: { width: 1280, height: 800 },
    hasTouch: false,
    permissions: ["clipboard-read", "clipboard-write"],
  });

  test("queues offline report on explicit opt-in, persists across reopen, progresses to Published, and cancels pending upload", async ({
    page,
  }) => {
    const state: { entries: MockOutboxEntry[]; onListPoll?: () => void } = {
      entries: [],
    };
    await mockOfflineOutboxFlow(page, state);
    await openHostProject(page);

    const help = await openHelpMenu(page, false);
    await help.getByRole("button", { name: "Report a problem" }).click();
    const report = page.getByRole("dialog", { name: "Export diagnostics" });
    await expect(report).toBeVisible();

    await report.getByRole("button", { name: "Export", exact: true }).click();
    await report
      .getByLabel("Describe the problem")
      .fill("Offline export failure for outbox test");
    await report.getByRole("checkbox").check();
    await report.getByRole("button", { name: "Submit report" }).click();

    const queueBtn = report.getByRole("button", { name: "Send when online" });
    await expect(queueBtn).toBeVisible();
    await expect(
      report.getByRole("link", { name: "Save diagnostics ZIP" }),
    ).toBeVisible();
    expect(state.entries).toHaveLength(0);
    await expectPageAxeClean(page, '[role="dialog"]');

    await queueBtn.focus();
    await page.keyboard.press("Enter");

    const reports = page.getByRole("dialog", { name: "Reports" });
    await expect(reports).toBeVisible();
    await expect(
      reports.getByText("Saved on this computer", { exact: true }),
    ).toBeVisible();
    await expect(reports.getByRole("link", { name: "Save ZIP" })).toBeVisible();

    // Close Help, reopen, verify pending badge on Reports row and step back in.
    await page.keyboard.press("Escape");
    await expect(reports).toBeHidden();

    const helpAgain = await openHelpMenu(page, false);
    const reportsRow = helpAgain.getByRole("button", {
      name: "Reports, 1 pending",
    });
    await expect(reportsRow).toBeVisible();

    // Add a second saved entry to exercise cancel alongside progression of the first entry.
    state.entries.push({
      ...state.entries[0],
      id: "outbox-000000000000000000000009",
    });

    await reportsRow.focus();
    await page.keyboard.press("Enter");
    const reportsReopened = page.getByRole("dialog", { name: "Reports" });
    await expect(reportsReopened).toBeVisible();

    // Cancel the second pending entry.
    await reportsReopened
      .getByRole("button", { name: "Cancel pending upload" })
      .nth(1)
      .click();
    await expect(
      reportsReopened.getByText("Cancelled", { exact: true }),
    ).toBeVisible();

    // Advance the first entry through Sending -> Report received -> Published on subsequent polls.
    let pollStep = 0;
    state.onListPoll = () => {
      pollStep += 1;
      const first = state.entries[0];
      if (!first) return;
      if (pollStep === 1) {
        state.entries[0] = { ...first, state: "sending", can_retry: false };
      } else if (pollStep === 2) {
        state.entries[0] = {
          ...first,
          state: "received",
          has_local_payload: false,
          can_cancel: false,
          can_retry: true,
          can_delete: true,
          support_reference: SUPPORT_REF,
          status_url: STATUS_URL,
          report_status: "queued",
          accepted_at: "2026-12-04T00:01:00Z",
          receipt_expires_at: "2027-01-03T00:01:00Z",
        };
      } else if (pollStep >= 3) {
        state.entries[0] = {
          ...first,
          state: "published",
          has_local_payload: false,
          can_cancel: false,
          can_retry: false,
          can_delete: true,
          support_reference: SUPPORT_REF,
          status_url: STATUS_URL,
          report_status: "published",
          issue_url: ISSUE_URL,
          accepted_at: "2026-12-04T00:01:00Z",
          receipt_expires_at: "2027-01-03T00:01:00Z",
        };
      }
    };

    await expect(
      reportsReopened.getByText("Sending", { exact: true }),
    ).toBeVisible({
      timeout: 8_000,
    });
    await expect(
      reportsReopened.getByText("Report received", { exact: true }),
    ).toBeVisible({
      timeout: 8_000,
    });
    await expect(reportsReopened.getByText(SUPPORT_REF)).toBeVisible();
    await expect(
      reportsReopened.getByText("Published", { exact: true }),
    ).toBeVisible({
      timeout: 8_000,
    });

    const copyRefBtn = reportsReopened.getByRole("button", {
      name: "Copy reference",
    });
    await copyRefBtn.focus();
    await page.keyboard.press("Enter");
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      SUPPORT_REF,
    );

    const copyIssueBtn = reportsReopened.getByRole("button", {
      name: "Copy issue link",
    });
    await copyIssueBtn.focus();
    await page.keyboard.press("Enter");
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      ISSUE_URL,
    );
    await expect(
      reportsReopened.getByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", ISSUE_URL);
    await expectPageAxeClean(page, '[role="dialog"]');
  });
});

test.describe("Help offline outbox (phone touch)", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });

  test("meets 44px touch targets for offline opt-in and Reports actions with clean axe", async ({
    page,
  }) => {
    const state: { entries: MockOutboxEntry[] } = {
      entries: [
        {
          id: "outbox-000000000000000000000005",
          state: "published",
          queued_at: "2026-12-03T00:00:00Z",
          expires_at: "2026-12-10T00:00:00Z",
          updated_at: "2026-12-03T00:05:00Z",
          app_version: "1.0.0",
          bundle_size_bytes: 2048,
          attempts: 1,
          has_local_payload: false,
          cancelled_in_flight: false,
          can_retry: false,
          can_cancel: false,
          can_discard_local: false,
          can_delete: true,
          last_error_code: null,
          support_reference: SUPPORT_REF,
          status_url: STATUS_URL,
          report_status: "published",
          issue_url: ISSUE_URL,
          accepted_at: "2026-12-03T00:01:00Z",
          receipt_expires_at: "2027-01-02T00:01:00Z",
        },
      ],
    };
    await mockOfflineOutboxFlow(page, state);
    await openHostProject(page);

    const help = await openHelpMenu(page, true);
    await help.getByRole("button", { name: "Report a problem" }).tap();
    const report = page.getByRole("dialog", { name: "Export diagnostics" });
    await report.getByRole("button", { name: "Export", exact: true }).tap();
    await report
      .getByLabel("Describe the problem")
      .fill("Touch offline opt-in check");
    await report.getByRole("checkbox").tap();
    await report.getByRole("button", { name: "Submit report" }).tap();

    const queueBtn = report.getByRole("button", { name: "Send when online" });
    await expect(queueBtn).toBeVisible();
    const queueBox = await queueBtn.boundingBox();
    expect(queueBox).not.toBeNull();
    expect(queueBox!.height).toBeGreaterThanOrEqual(43.5);
    await expectPageAxeClean(page, '[role="dialog"]');

    await queueBtn.tap();
    const reports = page.getByRole("dialog", { name: "Reports" });
    await expect(reports).toBeVisible();
    await expect(
      reports.getByText("Saved on this computer", { exact: true }),
    ).toBeVisible();

    for (const locator of [
      reports.getByRole("link", { name: "Save ZIP" }),
      reports.getByRole("button", { name: "Cancel pending upload" }),
      reports.getByRole("button", { name: "Copy reference" }),
      reports.getByRole("button", { name: "Copy issue link" }),
    ]) {
      const box = await locator.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.height).toBeGreaterThanOrEqual(43.5);
    }

    await reports.getByRole("button", { name: "Copy reference" }).tap();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      SUPPORT_REF,
    );
    await reports.getByRole("button", { name: "Cancel pending upload" }).tap();
    await expect(reports.getByText("Cancelled", { exact: true })).toBeVisible();
    await expectPageAxeClean(page, '[role="dialog"]');
  });
});
