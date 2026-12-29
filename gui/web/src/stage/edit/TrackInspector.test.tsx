import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./TrackInspector.stories";

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const S = composeStories(stories);
const DUCK = "Duck music under speech";

describe("Track inspector", () => {
  it("shows a voice track's level, name, kind and person, with no ducking", async () => {
    const { canvas } = await show(S.Track);
    expect(canvas.getByRole("spinbutton", { name: "Level" })).toBeVisible();
    expect(canvas.getByRole("textbox", { name: "Name" })).toHaveValue("Mira");
    const kind = canvas.getByRole("group", { name: "Kind" });
    expect(within(kind).getByRole("button", { name: "Voice" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(canvas.getByRole("radio", { name: /Mira/ })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(canvas.queryByRole("button", { name: DUCK })).toBeNull();
  });

  it("offers no person on a music track", async () => {
    const { canvas } = await show(S.TrackMusic);
    const kind = canvas.getByRole("group", { name: "Kind" });
    expect(within(kind).getByRole("button", { name: "Music" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(canvas.queryByRole("radiogroup")).toBeNull();
    expect(canvas.queryByRole("button", { name: "Add person" })).toBeNull();
  });

  it.each(["TrackMusicDuckReady", "TrackMusicDuckPhone"] as const)(
    "offers ducking with its plan in %s",
    async (name) => {
      const { canvas } = await show(S[name]);
      expect(
        canvas.getByText(
          "Lowers 1 music track by 18 dB while people speak. Your own volume points above the dip are lowered during speech, never raised, and restored when you duck again.",
        ),
      ).toBeVisible();
      expect(canvas.getByRole("button", { name: DUCK })).toBeEnabled();
    },
  );

  it("offers Duck again when earlier dips are out of date", async () => {
    const { canvas } = await show(S.TrackMusicDuckStale);
    expect(
      canvas.getByText("Ducking may be out of date. Duck again.", {
        selector: "p",
      }),
    ).toBeVisible();
    expect(canvas.getByRole("button", { name: "Duck again" })).toBeEnabled();
  });

  it.each([
    ["TrackMusicDuckCurrent", "Music already follows the speech."],
    ["TrackMusicDuckChecking", "Checking your music tracks..."],
  ] as const)("gates ducking in %s", async (name, text) => {
    const { canvas } = await show(S[name]);
    expect(canvas.getByText(text, { selector: "p" })).toBeVisible();
    expect(canvas.getByRole("button", { name: DUCK })).toBeGated();
  });

  it("still offers ducking when the check cannot be made", async () => {
    const { canvas } = await show(S.TrackMusicDuckUnreachable);
    expect(
      canvas.getByText("Could not check the music tracks. You can still duck."),
    ).toBeVisible();
    expect(canvas.getByRole("button", { name: DUCK })).toBeEnabled();
  });

  it("is read-only for a Viewer link", async () => {
    const { canvas } = await show(S.TrackReadOnly);
    expect(canvas.getByRole("spinbutton", { name: "Level" })).toBeVisible();
    expect(canvas.queryByRole("textbox", { name: "Name" })).toBeNull();
    expect(canvas.queryByRole("group", { name: "Kind" })).toBeNull();
    expect(canvas.queryByRole("radiogroup")).toBeNull();
    expect(canvas.getByText("Voice")).toBeVisible();
    expect(canvas.queryByRole("button", { name: "Remove track" })).toBeNull();
    expect(canvas.queryByRole("button", { name: DUCK })).toBeNull();
  });

  it("offers the track's actions in the dock", async () => {
    const { canvas } = await show(S.TrackActionBar);
    for (const name of ["Hear", "Remove", "More", "Inspect"])
      expect(canvas.getByRole("button", { name })).toBeEnabled();
  });
});
