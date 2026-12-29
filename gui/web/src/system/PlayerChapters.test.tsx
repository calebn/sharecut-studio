import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { PlayerChapters } from "./PlayerChapters";

it("draws each chapter once after one goes, also when two share a title", () => {
  const rows = [
    { title: "Intro", time: "0:00", at: 0 },
    { title: "Ad break", time: "5:00", at: 0 },
    { title: "Talk", time: "6:00", at: 0 },
    { title: "Ad break", time: "20:00", at: 0 },
  ];
  const { rerender } = render(<PlayerChapters chapters={rows} />);
  rerender(<PlayerChapters chapters={rows.slice(1)} />);
  expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual([
    "Ad break5:00",
    "Talk6:00",
    "Ad break20:00",
  ]);
});
