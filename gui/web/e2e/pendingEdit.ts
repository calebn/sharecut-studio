import { expect, type Page } from "@playwright/test";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import {
  inspectSelectionByKey,
  openPanel,
  openProjectWithPreparedPlayback,
} from "./stageNav";

/**
 * Suggest a 0–2 s cut on the first dialogue track through the document plane
 * on an isolated project and open its pending edit in the inspector.
 *
 * The GUI has no one-click "suggest a cut here" control (#532), so the helper
 * sends the `SuggestPendingEdit` command an agent or share guest would send.
 */
export async function openSuggestedPendingEdit(
  page: Page,
  projectPath: string,
  options: { reason?: string; inspect?: boolean } = {},
): Promise<string> {
  assertDisposableE2eProject(projectPath);
  if (projectPath === e2eProjectPath) {
    throw new Error("A pending suggestion requires a private test project");
  }
  const { reason = "guest:suggest", inspect = true } = options;
  await openProjectWithPreparedPlayback(page, projectPath);
  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    /aligned dialogue/i,
  );
  const response = await page.evaluate(
    async ({ projectPath, reason }) => {
      const query = `?path=${encodeURIComponent(projectPath)}`;
      const project = (await (
        await fetch(`/api/project${query}&phase=shell`)
      ).json()) as { tracks: { id: string; role?: string }[] };
      const track =
        project.tracks.find((t) => t.role === "dialogue") ?? project.tracks[0];
      const res = await fetch(`/api/document/command${query}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          type: "SuggestPendingEdit",
          payload: {
            track_id: track.id,
            start: 0,
            end: 2,
            reason,
          },
          client_id: "e2e-suggest",
          role: "viewer",
          client_seq: Date.now(),
        }),
      });
      return { status: res.status, ok: res.ok, body: await res.text() };
    },
    { projectPath, reason },
  );
  const receipt = `SuggestPendingEdit HTTP ${response.status}: ${response.body}`;
  if (!response.ok) throw new Error(receipt);
  const body = JSON.parse(response.body) as {
    command?: { payload?: { result?: { id?: string } } };
  };
  const editId = body.command?.payload?.result?.id;
  if (!editId) throw new Error(`Missing new edit id. ${receipt}`);

  const panels = page.getByRole("main", { name: "Review" });
  await openPanel(page, "queue");
  const row = panels.locator(
    '[data-kind]:not([data-kind="comment"]) > .sys-queue-main',
  );
  await expect(row).toHaveCount(1);
  await row.click();
  await panels.getByRole("button", { name: "Open in Edit" }).click();
  await expect(page.locator(".pending-overlay.selected")).toHaveAttribute(
    "data-pending-id",
    editId,
  );
  if (inspect) {
    await inspectSelectionByKey(page);
    await expect(
      page.getByRole("heading", { name: "Pending edit" }),
    ).toBeVisible();
  }
  return editId;
}
