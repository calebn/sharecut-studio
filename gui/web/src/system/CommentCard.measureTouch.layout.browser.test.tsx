import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { CommentCard } from "./CommentCard";

afterEach(cleanup);

const noop = () => {};

it("holds 44 px for each action of a comment, however short its text", async () => {
  await page.viewport(390, 844);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  render(
    <CommentCard
      comment={{
        id: "c1",
        author: "Rosa",
        body: "Trim the cough.",
        resolved: false,
        replies: [],
        actions: [
          { id: "a1", text: "a", done: true, doneBy: "Sam" },
          { id: "a2", text: "b", done: false },
        ],
      }}
      onSelect={noop}
      onResolve={noop}
      onToggleAction={noop}
    />,
  );
  await document.fonts.ready;
  const rows = [...document.querySelectorAll(".sys-comment-action-label")];
  expect(rows).toHaveLength(2);
  for (const row of rows) {
    const box = row.getBoundingClientRect();
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.width).toBeGreaterThanOrEqual(43.5);
  }
});
