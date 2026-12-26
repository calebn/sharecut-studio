import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { withShareableProject } from "./shareableProject";
import { openDeliverOutput, openProject } from "./stageNav";

test.use({ viewport: { width: 1280, height: 800 } });

test("host reviews, rejects ungrounded, and accepts grounded show notes and clip copy in Deliver", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    const projectDir = path.dirname(projectPath);
    const raw = JSON.parse(fs.readFileSync(projectPath, "utf8")) as {
      social?: { clip_candidates?: unknown[] };
    };
    raw.social = {
      ...(raw.social ?? {}),
      clip_candidates: [
        {
          id: "clip_hamlet",
          track_id: "reference",
          start: 2.38,
          end: 11.9,
          score: 0.91,
          title_suggestion: "Old clip title",
          caption_suggestion: "",
          transcript_excerpt:
            "my uncle was delighted for myself moody and dissatisfied i appeared almost to expect a glimpse of the ghost of hamlet",
          speaker: "reference",
          review_required: false,
          approved: true,
        },
      ],
    };
    fs.writeFileSync(projectPath, JSON.stringify(raw, null, 2));

    const deliverDir = path.join(projectDir, "artifacts", "deliver");
    fs.mkdirSync(deliverDir, { recursive: true });
    fs.writeFileSync(
      path.join(deliverDir, "grounded_copy.json"),
      JSON.stringify(
        {
          schema_version: 1,
          show_notes: [
            {
              id: "sn_hamlet",
              kind: "bullet",
              at_sec: 2.38,
              clock: "0:02",
              text: "Expecting a glimpse of the ghost of Hamlet while Uncle was delighted.",
              source_quote:
                "my uncle was delighted ... expect a glimpse of the ghost of hamlet",
              status: "pending",
              grounding_issues: [],
              grounded: true,
              created_at: "2026-12-17T00:00:00Z",
              decided_at: null,
              author: "agent",
              removed: false,
            },
            {
              id: "sn_sky",
              kind: "link_callout",
              at_sec: 8.5,
              clock: "0:08",
              text: "Antonia pointed up to the sky with a questioning glance.",
              source_quote:
                "antonia pointed up to the sky and questioned me with her glance",
              status: "pending",
              grounding_issues: [],
              grounded: true,
              created_at: "2026-12-17T00:00:00Z",
              decided_at: null,
              author: "agent",
              removed: false,
            },
            {
              id: "sn_fake",
              kind: "bullet",
              at_sec: 2.38,
              clock: "0:02",
              text: "Sponsored by FakeCorp with 99% off.",
              source_quote: null,
              status: "pending",
              grounding_issues: [
                {
                  kind: "unsupported_number",
                  token: "99%",
                  message: "Number '99%' does not appear in the transcript.",
                },
                {
                  kind: "unsupported_name",
                  token: "FakeCorp",
                  message:
                    "Name or reference 'FakeCorp' is not supported by the transcript or roster.",
                },
              ],
              grounded: false,
              created_at: "2026-12-17T00:00:00Z",
              decided_at: null,
              author: "agent",
              removed: false,
            },
          ],
          clip_copy: [
            {
              id: "cc_hamlet",
              clip_id: "clip_hamlet",
              title: "A glimpse of the ghost of Hamlet",
              post: "Antonia pointed up to the sky while Uncle was delighted.",
              start_sec: 2.38,
              end_sec: 11.9,
              clock: "0:02-0:11",
              status: "pending",
              grounding_issues: [],
              grounded: true,
              created_at: "2026-12-17T00:00:00Z",
              decided_at: null,
              author: "agent",
            },
          ],
        },
        null,
        2,
      ),
    );

    await openProject(page, projectPath, { stage: "deliver" });
    await openDeliverOutput(page, "Show notes and feed");

    const tray = page.locator("[data-grounded-copy-tray]");
    await expect(tray).toBeVisible();
    await expect(
      tray.getByRole("heading", { name: "Proposed show notes and clip copy" }),
    ).toBeVisible();
    await expect(tray.getByText("Link callout")).toBeVisible();

    await expectSurfaceAxeClean(page, "[data-grounded-copy-tray]");

    // Ungrounded bullet cannot be accepted and can be rejected cleanly.
    const badItem = tray.locator("li", {
      hasText: "Sponsored by FakeCorp with 99% off.",
    });
    await expect(
      badItem.getByRole("button", { name: "Accept" }),
    ).toBeDisabled();
    await badItem.getByRole("button", { name: "Reject" }).click();
    await expect(badItem).toBeHidden();
    await expect(tray.getByText("Reviewed show notes (1)")).toBeVisible();

    // Accept all remaining grounded proposals (2 bullets + 1 approved clip copy).
    await tray.getByRole("button", { name: "Accept all grounded (3)" }).click();

    await expect(tray.getByText("All proposals reviewed.")).toBeVisible();
    await expect(tray.getByRole("button", { name: "Copy post" })).toBeVisible();
    await expect(tray.getByText("Reviewed show notes (3)")).toBeVisible();

    // Live Podcast listing updates with the accepted grounded highlights & links mentioned.
    const listing = page.getByRole("article", {
      name: "How it will look in a podcast app",
    });
    await expect(listing).toContainText(
      "Expecting a glimpse of the ghost of Hamlet",
    );
    await expect(listing).toContainText("Antonia pointed up to the sky");
    await expect(listing).not.toContainText("FakeCorp");
  });
});
