import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RoomTile } from "./RoomTile";

describe("RoomTile with a numbered name", () => {
  it("keeps the number apart from the name so a long name cannot cut it off", () => {
    render(
      <RoomTile
        person={{
          name: "Alexandra Montgomery (2)",
          number: "(2)",
          colorIndex: 1,
        }}
        presence="live"
      />,
    );
    expect(
      screen.getByRole("group", { name: /^Alexandra Montgomery \(2\)/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("(2)")).not.toBe(
      screen.getByText("Alexandra Montgomery"),
    );
  });

  it("leaves brackets somebody typed inside the name", () => {
    render(
      <RoomTile
        person={{ name: "Ava (1990)", colorIndex: 1 }}
        presence="live"
      />,
    );
    expect(screen.getByText("Ava (1990)")).toBeInTheDocument();
  });
});
