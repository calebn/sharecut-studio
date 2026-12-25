import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Icon } from "./Icon";

describe("Icon", () => {
  it("keeps decorative a11y after rest props", () => {
    const { container } = render(
      <Icon name="fit" aria-hidden={false} role="presentation" />,
    );
    const svg = container.querySelector("svg");
    expect(svg?.getAttribute("aria-hidden")).toBe("true");
    expect(svg?.getAttribute("role")).toBeNull();
  });

  it("exposes label as an img when provided", () => {
    const { container } = render(<Icon name="fit" label="Fit" />);
    const svg = container.querySelector("svg");
    expect(svg?.getAttribute("role")).toBe("img");
    expect(svg?.getAttribute("aria-hidden")).toBeNull();
    expect(svg).toHaveAccessibleName("Fit");
    expect(container.querySelector("title")).toBeNull();
  });

  it.each(["play", "pause", "stop"] as const)(
    "uses the shared stroke contract and fills the %s glyph",
    (name) => {
      const { container } = render(<Icon name={name} />);
      const svg = container.querySelector("svg");
      expect(svg).toHaveAttribute("stroke", "currentColor");
      expect(svg).toHaveAttribute("stroke-width", "1.75");
      const shapes = container.querySelectorAll("path, rect");
      expect(shapes.length).toBeGreaterThan(0);
      for (const shape of shapes) {
        expect(shape).toHaveAttribute("fill", "currentColor");
      }
    },
  );

  it("renders the fitHeight glyph", () => {
    const { container } = render(<Icon name="fitHeight" />);
    const svg = container.querySelector("svg");
    expect(svg?.querySelectorAll("path").length).toBeGreaterThan(0);
  });

  it("draws the range glyph as a dashed marquee", () => {
    const { container } = render(<Icon name="range" />);
    expect(container.querySelector("rect")).toHaveAttribute("stroke-dasharray");
  });

  it.each([
    "check",
    "refresh",
    "seek",
    "undo",
    "redo",
    "zoomIn",
    "zoomOut",
  ] as const)("renders the %s glyph", (name) => {
    const { container } = render(<Icon name={name} />);
    const svg = container.querySelector("svg");
    expect(svg?.querySelectorAll("path").length).toBeGreaterThan(0);
  });
});
