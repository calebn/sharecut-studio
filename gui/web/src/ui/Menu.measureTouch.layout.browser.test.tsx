import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { Menu, MenuItem } from "./Menu";

afterEach(cleanup);

it("gives every menu row 44 px under a finger outside the phone shell", async () => {
  await page.viewport(820, 800);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  expect(document.documentElement.dataset.shell).not.toBe("phone");
  render(
    <Menu
      open
      onOpenChange={() => {}}
      label="Actions"
      trigger={(props) => (
        <button type="button" {...props}>
          Actions
        </button>
      )}
    >
      <MenuItem>Rename</MenuItem>
      <MenuItem>Delete</MenuItem>
    </Menu>,
  );
  await document.fonts.ready;
  const rows = screen.getAllByRole("menuitem");
  expect(rows).toHaveLength(2);
  for (const row of rows) {
    expect(row.getBoundingClientRect().height).toBeGreaterThanOrEqual(43.5);
  }
});
