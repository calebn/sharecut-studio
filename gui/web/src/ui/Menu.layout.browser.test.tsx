import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { SystemIcon } from "../system/SystemIcon";
import { Menu, MenuItem } from "./Menu";
import "../styles/daw.css";

afterEach(cleanup);

describe("a menu row with an icon and a shortcut", () => {
  it("sets the icon apart from the label, on one centre line", async () => {
    render(
      <Menu
        open
        onOpenChange={() => {}}
        label="More"
        className="ui-menu-root sys-menu"
        trigger={(props) => (
          <button type="button" {...props}>
            More
          </button>
        )}
      >
        <MenuItem shortcut="S">
          <SystemIcon name="scissors" size={16} />
          Split
        </MenuItem>
      </Menu>,
    );
    const row = await screen.findByRole("menuitem", { name: /Split/ });
    await document.fonts.ready;
    const icon = row.querySelector("svg")!.getBoundingClientRect();
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    let text = walker.nextNode();
    while (text && !text.textContent?.includes("Split"))
      text = walker.nextNode();
    const range = document.createRange();
    range.selectNodeContents(text!);
    const label = range.getBoundingClientRect();
    const mid = (r: DOMRect) => r.top + r.height / 2;
    expect(label.left - icon.right).toBeGreaterThanOrEqual(8);
    expect(Math.abs(mid(icon) - mid(label))).toBeLessThanOrEqual(2);
    expect(
      Math.abs(mid(label) - mid(row.getBoundingClientRect())),
    ).toBeLessThanOrEqual(2);
  });
});
