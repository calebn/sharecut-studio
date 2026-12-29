import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import { EPISODE_DURATION_SEC } from "../../test/episodeFixture";
import * as stories from "./ClipInspector.stories";

setProjectAnnotations(preview);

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

const S = composeStories(stories);
const spin = (name: string) => screen.findByRole("spinbutton", { name });
const shape = async (name: string) =>
  within(await screen.findByRole("group", { name }));
const usedSource = () => screen.queryByRole("img", { name: /Used source:/ });

describe("ClipInspector", () => {
  it("offers an editor the fields, track move, source map and reduction switch", async () => {
    await show(S.Clip);
    expect(await spin("Fade in")).toBeVisible();
    expect(screen.getByRole("spinbutton", { name: "Start" })).toBeVisible();
    expect(screen.getByRole("group", { name: "Move to track" })).toBeVisible();
    expect(usedSource()).toBeVisible();
    expect(
      screen.getByRole("switch", { name: "Auto reduction" }),
    ).toBeChecked();
    expect(
      screen.getByRole("button", { name: "Show regions" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("gives a viewer the values with no editing controls", async () => {
    await show(S.ClipReadOnly);
    expect(await spin("Source start")).toBeVisible();
    expect(usedSource()).toBeVisible();
    expect(screen.queryByRole("button", { name: "Ripple delete" })).toBeNull();
    expect(screen.queryByRole("switch", { name: "Auto reduction" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Show regions" })).toBeNull();
    expect(screen.getByText("On")).toBeVisible();
  });

  it("shows both joins of a joined clip", async () => {
    await show(S.ClipJoins);
    const start = await spin("Start join length");
    expect(start).toHaveAttribute("aria-valuenow", "120");
    expect(start).toHaveAttribute("aria-valuetext", "120 ms");
    expect(
      screen.getByRole("spinbutton", { name: "End join length" }),
    ).toHaveAttribute("aria-valuenow", "60");
    expect(
      within(screen.getByRole("group", { name: "End join" })).getByRole(
        "button",
        { name: "Fade" },
      ),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("spinbutton", { name: "Start join offset" }),
    ).toBeVisible();
  });

  it("makes a viewer's join values read-only", async () => {
    await show(S.ClipJoinsReadOnly);
    expect(await spin("Start join offset")).toHaveAttribute(
      "aria-readonly",
      "true",
    );
    expect(screen.queryByRole("group", { name: "Start join" })).toBeNull();
  });

  it("says Mixed for differing fades across clips, with no edge fields", async () => {
    await show(S.MultiClip);
    expect(await spin("Fade in")).toHaveAttribute("aria-valuetext", "Mixed");
    expect(screen.queryByRole("spinbutton", { name: "Start" })).toBeNull();
  });

  it("shows the gain with its range", async () => {
    await show(S.Gain);
    const gain = await spin("Gain");
    expect(gain).toHaveAttribute("aria-valuenow", "-6");
    expect(gain).toHaveAttribute("aria-valuemin", "-60");
    expect(gain).toHaveAttribute("aria-valuemax", "12");
  });

  it("makes a viewer's gain read-only", async () => {
    await show(S.GainReadOnly);
    expect(await spin("Gain")).toHaveAttribute("aria-readonly", "true");
  });

  it("says Mixed for differing gains", async () => {
    await show(S.GainMixed);
    expect(await spin("Gain")).toHaveAttribute("aria-valuetext", "Mixed");
  });

  it("presses the clip's fade shapes", async () => {
    await show(S.FadeCurve);
    expect(
      (await shape("Fade in shape")).getByRole("button", { name: "S" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      (await shape("Fade out shape")).getByRole("button", {
        name: "Equal power",
      }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("presses no shape when the clips differ", async () => {
    await show(S.FadeCurveMixed);
    expect(
      (await shape("Fade in shape, Mixed")).queryByRole("button", {
        pressed: true,
      }),
    ).toBeNull();
  });

  it("gates Linear on the fade that meets a cut, not the other", async () => {
    await show(S.FadeCurveAtCut);
    expect(
      (await shape("Fade in shape")).getByRole("button", { name: "Linear" }),
    ).toBeGated();
    expect(
      (await shape("Fade out shape")).getByRole("button", { name: "Linear" }),
    ).toBeEnabled();
  });

  it("gates Linear on a blended join", async () => {
    await show(S.FadeCurveBlended);
    expect(
      (await shape("Fade in shape")).getByRole("button", { name: "Linear" }),
    ).toBeGated();
  });

  it("says the clip is the bound when a fade fills it", async () => {
    await show(S.FadeAtClipBound);
    expect(await spin("Fade in")).toHaveAttribute("aria-valuenow", "400");
    expect(
      screen.getByRole("img", {
        name: new RegExp(
          `^Used source: 0 to 0\\.4 s of ${EPISODE_DURATION_SEC} s`,
        ),
      }),
    ).toBeVisible();
    expect(
      screen.getByText(/Fade in is as long as this clip allows/),
    ).toBeVisible();
  });

  it("omits the source map when the source length is unknown", async () => {
    await show(S.SourceUnmeasured);
    expect(await spin("Source start")).toBeVisible();
    expect(usedSource()).toBeNull();
  });
});
