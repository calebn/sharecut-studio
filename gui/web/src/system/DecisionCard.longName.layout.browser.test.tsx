import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { DecisionCard } from "./DecisionCard";

let root: Root | undefined;
let container: HTMLElement | undefined;

afterEach(() => {
  root?.unmount();
  container?.remove();
  root = undefined;
  container = undefined;
});

/** A file name from a long episode name: nowhere to break. */
const NAME = `${"Episode_Twelve_The_River_That_Forgot_Its_Own_Name_".repeat(2)}.feed.xml`;

describe("decision card text with no break points", () => {
  it("wraps inside a phone card, so the end of a file name can be read", async () => {
    await page.viewport(390, 844);
    container = document.body.appendChild(document.createElement("div"));
    root = createRoot(container);
    root.render(
      <DecisionCard
        kind="proposal"
        layout="phone"
        title="Write the feed file"
        time="0:00"
        excerpt={NAME}
        why={`Writes ${NAME}, replacing the one there.`}
        notes={[`Copies ${NAME} beside it.`]}
      />,
    );
    await expect
      .poll(() => container?.querySelector(".sys-decision-why"))
      .toBeTruthy();
    const lines = container.querySelectorAll(
      ".sys-decision-why, .sys-decision-excerpt",
    );
    expect(lines.length).toBe(3);
    for (const line of lines) {
      expect(line.scrollWidth).toBeLessThanOrEqual(line.clientWidth);
    }
  });

  it("wraps a comment's body", async () => {
    await page.viewport(390, 844);
    container = document.body.appendChild(document.createElement("div"));
    root = createRoot(container);
    root.render(
      <DecisionCard
        kind="comment"
        layout="phone"
        title="Comment"
        time="0:00"
        comment={{ author: { name: "Ana" }, time: "0:00", body: NAME }}
      />,
    );
    const body = () =>
      container?.querySelector(".sys-decision-comment > p:last-child");
    await expect.poll(body).toBeTruthy();
    const line = body() as HTMLElement;
    expect(line.scrollWidth).toBeLessThanOrEqual(line.clientWidth);
  });
});
