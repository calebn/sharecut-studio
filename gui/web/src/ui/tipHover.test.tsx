import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SelectionObject } from "../system/SelectionObject";
import { VerbButton } from "../system/VerbButton";
import { bubble, restOn, withTooltips } from "../test/tooltip";
import { Avatar } from "./Avatar";
import { Button } from "./Button";
import { CloseButton } from "./CloseButton";
import { CommandButton } from "./CommandButton";
import { MenuItem } from "./Menu";
import { Pill } from "./Pill";
import { ToggleButton } from "./ToggleButton";

describe("a real hover on each shared control that takes a tip", () => {
  withTooltips();

  it.each([
    ["Button", <Button tip="Rest here">Go</Button>],
    [
      "ToggleButton",
      <ToggleButton pressed tip="Rest here">
        Go
      </ToggleButton>,
    ],
    ["CloseButton", <CloseButton tip="Rest here" />],
    [
      "CommandButton",
      <CommandButton commandId="transport.togglePlay" tip="Rest here">
        Go
      </CommandButton>,
    ],
    ["MenuItem", <MenuItem tip="Rest here">Go</MenuItem>],
    ["Pill", <Pill tip="Rest here">Go</Pill>],
    ["Avatar", <Avatar name="Rest here" />],
    ["SelectionObject", <SelectionObject icon="x" name="Rest here" />],
  ])("%s draws its tip and leaves no title", (_, element) => {
    const { container } = render(element);
    restOn(container.querySelector("[data-tip]")!);
    expect(bubble()).toHaveTextContent("Rest here");
    expect(container.querySelector("[title], svg title")).toBeNull();
  });

  it("VerbButton draws its name and key", () => {
    render(<VerbButton verb="comment" />);
    const button = screen.getByRole("button", { name: "Comment" });
    restOn(button);
    expect(bubble()).toHaveTextContent(/^Comment/);
  });
});
