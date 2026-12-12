import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { InspectorRow } from "./InspectorRow";

describe("InspectorRow", () => {
  it.each([
    ["id", "time"],
    ["omit", null],
  ] as const)("renders the requested marker mode (%s)", (rowMarker, marker) => {
    const { container } = render(
      <InspectorRow
        row={{
          id: "time",
          label: "Time",
          control: <input aria-label="Time" />,
        }}
        rowMarker={rowMarker}
      />,
    );
    if (marker) {
      expect(container.querySelector(".sys-inspector-row")).toHaveAttribute(
        "data-row",
        marker,
      );
    } else {
      expect(container.querySelector(".sys-inspector-row")).not.toHaveAttribute(
        "data-row",
      );
    }
    expect(screen.getByText("Time").nextElementSibling).toHaveClass(
      "sys-inspector-slot",
    );
    expect(screen.getByRole("textbox", { name: "Time" })).toBeInTheDocument();
  });

  it("marks an unlabelled row and keeps the direct slot child", () => {
    const { container } = render(
      <InspectorRow
        row={{ id: "end", control: <button type="button">End field</button> }}
        rowMarker="id"
      />,
    );
    const row = container.querySelector(".sys-inspector-row")!;
    expect(row).toHaveAttribute("data-unlabelled", "");
    expect(row.children).toHaveLength(1);
    expect(row.firstElementChild).toHaveClass("sys-inspector-slot");
    expect(row.querySelector("button")).toHaveTextContent("End field");
  });

  it("treats an empty label like an omitted label", () => {
    const { container } = render(
      <InspectorRow
        row={{
          id: "empty",
          label: "",
          control: <button type="button">Control</button>,
        }}
        rowMarker="omit"
      />,
    );
    const row = container.querySelector(".sys-inspector-row")!;
    expect(row).toHaveAttribute("data-unlabelled", "");
    expect(row.querySelector(".sys-inspector-label")).toBeNull();
  });
});
