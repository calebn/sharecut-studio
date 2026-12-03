import { expect } from "@playwright/test";
import { decideOnBar } from "./actionBar";
import { test } from "./isolatedProject";
import { openSuggestedPendingEdit } from "./pendingEdit";

const APPROVED = {
  ok: true,
  type: "Applied",
  review_result: { count: 1, held: [] },
  command: { payload: { result: { count: 1 } } },
};

test("explicit interactive approval sends one command without an override flag", async ({
  page,
  isolatedProject,
}) => {
  const approvals: Record<string, unknown>[] = [];
  await openSuggestedPendingEdit(page, isolatedProject);
  await page.route("**/api/document/command**", async (route) => {
    const body = route.request().postDataJSON() as {
      type?: string;
      payload?: Record<string, unknown>;
    } | null;
    if (body?.type !== "ApproveEdits") {
      await route.continue();
      return;
    }
    approvals.push(body.payload ?? {});
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(APPROVED),
    });
  });

  await decideOnBar(page, "Approve");

  await expect.poll(() => approvals.length).toBe(1);
  expect(approvals[0]).not.toHaveProperty("confirm_cut_speech");
  await expect(page.getByRole("button", { name: "Cut anyway" })).toHaveCount(0);
  await expect(
    page
      .getByRole("region", { name: "Status messages" })
      .getByText("Approved 1 pending edit", { exact: true }),
  ).toBeVisible();
});
