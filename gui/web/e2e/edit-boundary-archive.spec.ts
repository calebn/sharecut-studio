import { expect, test } from "@playwright/test";
import type { ProjectView } from "../src/types/project";
import {
  postDocumentCommand,
  postHistoryMove,
  waiveRefineGate,
} from "./documentCommand";
import { seatedRows } from "./seatedRows";
import { withShareableProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";

const CLIENT_ID = "e2e-edit-boundary-archive";

test("rolling a cut seam from its pill restores an archived transcript word through history", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );

    const waived = await waiveRefineGate(
      page,
      "e2e edit boundary archive",
      projectPath,
    );
    expect(waived.ok(), await waived.text()).toBe(true);
    await postDocumentCommand(
      page,
      CLIENT_ID,
      "CutRange",
      {
        mode: "ripple",
        start: 5,
        end: 15,
      },
      projectPath,
    );

    const afterCutResponse = await page.request.get(
      `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
    );
    expect(afterCutResponse.ok()).toBe(true);
    const afterCut = (await afterCutResponse.json()) as ProjectView;
    const boundary = afterCut.edit_boundaries?.find((candidate) =>
      candidate.cutaway_word_ids.some(
        (word) =>
          word.text.toLowerCase() === "dissatisfied" &&
          word.start === 5.37 &&
          word.end === 6.23,
      ),
    );
    expect(
      boundary,
      "the cutaway includes the reference word dissatisfied",
    ).toBeTruthy();
    const archivedWord = boundary!.cutaway_word_ids.find(
      (word) => word.text.toLowerCase() === "dissatisfied",
    );
    expect(archivedWord?.word_index).toBeLessThan(0);

    await openPanel(page, "transcript");

    const pill = page.locator(`[data-seam-id="${boundary!.id}"]`);
    await expect(pill).toBeVisible();
    await pill.scrollIntoViewIfNeeded();
    const edge = pill.locator('.sys-seam-edge[data-side="right"]');
    const box = await edge.boundingBox();
    expect(box).toBeTruthy();
    const x = box!.x + box!.width / 2;
    const y = box!.y + box!.height / 2;
    const rolls: Array<{ delta_sec?: number }> = [];
    page.on("request", (request) => {
      if (
        !request.url().includes("/api/document/command") ||
        request.method() !== "POST"
      ) {
        return;
      }
      const command = request.postDataJSON() as {
        type?: string;
        payload?: { delta_sec?: number };
      };
      if (command.type === "RollClipJoin") rolls.push(command.payload ?? {});
    });
    await page.mouse.move(x, y);
    await page.mouse.down();
    const rollResponse = page.waitForResponse((response) => {
      if (
        !response.url().includes("/api/document/command") ||
        response.request().method() !== "POST"
      ) {
        return false;
      }
      const command = response.request().postDataJSON() as { type?: string };
      return command.type === "RollClipJoin";
    });
    await page.mouse.move(x + 120, y, { steps: 6 });
    await expect(pill.locator(".sys-seam-readout")).toHaveText(/^\+\d+ ms$/);
    await page.mouse.up();
    const roll = await rollResponse;
    expect(roll.ok()).toBe(true);
    expect(rolls).toHaveLength(1);
    expect(rolls[0]?.delta_sec).toBeCloseTo(1.5, 1);

    await page.reload();
    const rolledResponse = await page.request.get(
      `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
    );
    expect(rolledResponse.ok()).toBe(true);
    const rolled = (await rolledResponse.json()) as ProjectView;
    const activeWord = seatedRows(rolled.transcript)
      .flatMap((utterance) => utterance.words ?? [])
      .find(
        (word) =>
          word.text.toLowerCase() === "dissatisfied" &&
          word.start === 5.37 &&
          word.mappable,
      );
    expect(
      activeWord,
      "dissatisfied is restored as an active mappable word",
    ).toBeTruthy();
    await openPanel(page, "transcript");
    await expect(
      page
        .locator(".sys-script-word")
        .filter({ hasText: /^dissatisfied$/ })
        .first(),
    ).toBeVisible();

    await postHistoryMove(page, CLIENT_ID, "UndoHistory", projectPath);
    await page.reload();
    const undoneResponse = await page.request.get(
      `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
    );
    expect(undoneResponse.ok()).toBe(true);
    const undone = (await undoneResponse.json()) as ProjectView;
    const undoneWord = seatedRows(undone.transcript)
      .flatMap((utterance) => utterance.words ?? [])
      .find(
        (word) =>
          word.text.toLowerCase() === "dissatisfied" &&
          word.start === 5.37 &&
          word.mappable,
      );
    expect(undoneWord, "undo archives dissatisfied again").toBeUndefined();
    expect(
      undone.edit_boundaries?.some((candidate) =>
        candidate.cutaway_word_ids.some(
          (word) =>
            word.text.toLowerCase() === "dissatisfied" &&
            word.start === 5.37 &&
            word.word_index < 0,
        ),
      ),
      "undo restores dissatisfied in the cutaway archive preview",
    ).toBe(true);

    await postHistoryMove(page, CLIENT_ID, "RedoHistory", projectPath);
    await page.reload();
    const redoneResponse = await page.request.get(
      `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
    );
    expect(redoneResponse.ok()).toBe(true);
    const redone = (await redoneResponse.json()) as ProjectView;
    const redoneWord = seatedRows(redone.transcript)
      .flatMap((utterance) => utterance.words ?? [])
      .find(
        (word) =>
          word.text.toLowerCase() === "dissatisfied" &&
          word.start === 5.37 &&
          word.mappable,
      );
    expect(
      redoneWord,
      "redo restores dissatisfied as an active mappable word",
    ).toBeTruthy();
  });
});
