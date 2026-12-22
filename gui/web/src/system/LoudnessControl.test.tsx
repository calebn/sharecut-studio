import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { LoudnessControl } from "./LoudnessControl";

it("is one radio group with a single tab stop and visible LUFS numbers", async () => {
  const { container } = render(
    <LoudnessControl projectDefault value="broadcast" onChange={vi.fn()} />,
  );
  const radios = screen.getAllByRole("radio");
  expect(radios.map((radio) => radio.textContent)).toEqual([
    "Project default",
    "Podcast −16 LUFS",
    "Broadcast −23 LUFS",
    "Streaming −14 LUFS",
  ]);
  expect(
    screen.getByRole("radio", { name: "Broadcast −23 LUFS" }),
  ).toBeChecked();
  expect(radios.map((radio) => radio.tabIndex)).toEqual([-1, -1, 0, -1]);
  await expectNoA11yViolations(container);
});

it("moves focus with the arrows and picks only on press", async () => {
  const onChange = vi.fn();
  render(<LoudnessControl value="podcast" onChange={onChange} />);
  await userEvent.tab();
  await userEvent.keyboard("{ArrowRight}");
  expect(screen.getByRole("radio", { name: /^Broadcast/ })).toHaveFocus();
  await userEvent.keyboard("{End}{ArrowRight}");
  expect(screen.getByRole("radio", { name: /^Podcast/ })).toHaveFocus();
  await userEvent.keyboard("{ArrowLeft}");
  expect(onChange).not.toHaveBeenCalled();
  await userEvent.keyboard(" ");
  expect(onChange).toHaveBeenCalledExactlyOnceWith("streaming");
});
