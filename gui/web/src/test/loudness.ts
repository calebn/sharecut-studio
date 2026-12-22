import { fireEvent, screen } from "@testing-library/react";

/** Deliver's loudness radios, opening its Change disclosure when it is closed. */
export function loudnessGroup(): HTMLElement {
  const change = screen.queryByRole("button", { name: "Change loudness" });
  if (change?.getAttribute("aria-expanded") === "false")
    fireEvent.click(change);
  return screen.getByRole("radiogroup", { name: "Loudness" });
}
