import { composeStories } from "@storybook/react-vite";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./ActionBar.stories";

const S = composeStories({
  ...stories,
  RangeSplitNarrow: { ...stories.RangeSplitNarrow, play: undefined },
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

const toolbar = () => screen.getByRole("toolbar", { name: "Actions" });
const names = () =>
  within(toolbar())
    .getAllByRole("button")
    .filter((button) => !button.classList.contains("sys-scope"))
    .map((button) => button.getAttribute("aria-label") ?? button.textContent);

it.each([
  ["AboveSelectionClearOfRuler", "above"],
  ["BelowSelectionNearRuler", "below"],
] as const)("%s keeps the bar clear of the ruler", async (name, side) => {
  await page.viewport(1280, 800);
  const canvas = await show(S[name]);
  const bar = toolbar().getBoundingClientRect();
  const selection = screen
    .getByTestId("ruler-selection")
    .getBoundingClientRect();
  const rulerEl = canvas.getElementsByClassName("timeline-ruler")[0];
  if (!rulerEl) throw new Error("Expected timeline ruler element");
  expect(bar.top).toBeGreaterThanOrEqual(
    rulerEl.getBoundingClientRect().bottom,
  );
  if (side === "above") expect(bar.bottom).toBeLessThanOrEqual(selection.top);
  else expect(bar.top).toBeGreaterThanOrEqual(selection.bottom);
});

it("keeps a pinned-away bar and Show edit inside the window", async () => {
  await page.viewport(1280, 800);
  await show(S.PinnedAway);
  expect(toolbar()).toBeVisible();
  expect(toolbar().getBoundingClientRect().bottom).toBeLessThanOrEqual(
    window.innerHeight,
  );
  expect(screen.getByRole("button", { name: "Show edit" })).toBeVisible();
});

it.each([
  [
    "PhoneDock390",
    ["Inspect", "Hear", "Keep", "Split", "Comment", "More", "Cut"],
  ],
  ["PhoneDockPlayhead", ["Split", "Add chapter", "Record", "Paste", "More"]],
  [
    "PhoneDockPlayhead390",
    ["Split", "Add chapter", "Record", "Paste", "Export", "Insert segment"],
  ],
] as const)("%s folds to the measured dock width", async (name, expected) => {
  await page.viewport(1280, 800);
  await show(S[name]);
  await expect.poll(names).toEqual(expected);
});

it("folds Export into More at a narrow width, on the floating bar and the dock", async () => {
  await page.viewport(320, 740);
  await show(S.RangeSplitNarrow);
  const exportOptionsRow = async (root: HTMLElement) => {
    const scope = within(root);
    expect(scope.queryByRole("button", { name: "Export options" })).toBeNull();
    await userEvent.click(scope.getByRole("button", { name: "More" }));
    const menu = await screen.findByRole("menu", { name: "More actions" });
    const labels = within(menu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent);
    const exportAt = labels.indexOf("Export");
    expect(exportAt).toBeGreaterThanOrEqual(0);
    expect(labels.slice(exportAt, exportAt + 2)).toEqual([
      "Export",
      "Export options",
    ]);
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Export options" }),
    );
    expect(S.RangeSplitNarrow.args.onVerb).toHaveBeenLastCalledWith(
      "export",
      "options",
    );
  };
  await exportOptionsRow(screen.getByTestId("range-split-floating-stage"));
  const sheet = await screen.findByRole("dialog", { name: "Export options" });
  expect(within(sheet).getByRole("group", { name: "Source" })).toBeVisible();
  const soloed = within(sheet).getByRole("button", { name: "Soloed" });
  await userEvent.click(soloed);
  expect(soloed).toHaveAttribute("aria-pressed", "true");
  await userEvent.keyboard("{Escape}");
  await expect
    .poll(() => screen.queryByRole("dialog", { name: "Export options" }))
    .toBeNull();
  await exportOptionsRow(screen.getByTestId("phone-dock"));
});
