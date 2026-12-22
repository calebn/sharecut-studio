import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import { SETTINGS } from "./deliverFixture";
import type { LoudnessId } from "./deliverLogic";
import { EpisodeLoudness } from "./EpisodeLoudness";

function Hosted({ defaultLufs }: { defaultLufs?: number }) {
  const [choice, setChoice] = useState<LoudnessId | null>(null);
  return (
    <EpisodeLoudness
      settings={SETTINGS}
      hostedLoudness={{ choice, defaultLufs, onChoice: setChoice }}
      partMode={false}
      options={{}}
      loudnessNoteId="note"
      projectLoudnessNote={null}
      onSettings={() => undefined}
    />
  );
}

const change = () => screen.getByRole("button", { name: "Change loudness" });

it("starts closed, and a pick closes it and returns focus to Change", async () => {
  render(<Hosted />);
  expect(screen.queryByRole("radiogroup")).toBeNull();
  expect(change()).toHaveAttribute("aria-expanded", "false");
  expect(
    screen.getByText("Apple Podcasts and most podcast hosts"),
  ).toBeVisible();
  await userEvent.click(change());
  await userEvent.click(screen.getByRole("radio", { name: /^Streaming/ }));
  expect(screen.queryByRole("radiogroup")).toBeNull();
  expect(change()).toHaveFocus();
  expect(
    screen.getByText("Loudness · Streaming −14 LUFS · One-off copy"),
  ).toBeVisible();
  expect(screen.getByText("Spotify and YouTube")).toBeVisible();
});

it.each([
  [-23, "Loudness · Broadcast −23 LUFS · Project default", "TV and radio"],
  [-18, "Loudness · −18 LUFS · Project default", null],
])("names the project's own %s LUFS as Project default", (lufs, row, hint) => {
  render(<Hosted defaultLufs={lufs} />);
  expect(screen.getByText(row)).toBeVisible();
  if (hint) expect(screen.getByText(hint)).toBeVisible();
  else expect(screen.queryByText(/radio|Spotify|Apple/)).toBeNull();
});
