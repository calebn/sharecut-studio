import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import App from "./App";
import { NOT_SERVED_ELEMENT_ID } from "./utils/notServed";

describe("App on a project this server does not serve", () => {
  afterEach(() => {
    document.getElementById(NOT_SERVED_ELEMENT_ID)?.remove();
    window.history.replaceState(null, "", "/");
  });

  function embed() {
    const script = document.createElement("script");
    script.type = "application/json";
    script.id = NOT_SERVED_ELEMENT_ID;
    script.textContent = JSON.stringify({
      name: "Maya",
      open_href: "/?project=x",
      home_href: "/?home=1",
    });
    document.head.append(script);
  }

  it("draws the Status cover from the facts the server embedded, with no API calls", () => {
    const script = document.createElement("script");
    script.type = "application/json";
    script.id = NOT_SERVED_ELEMENT_ID;
    script.textContent = JSON.stringify({
      name: "Rosa and Maya",
      open_href: "/?project=x",
      home_href: "/?home=1",
    });
    document.head.append(script);
    render(<App />);
    expect(
      screen.getByRole("heading", {
        name: "This episode isn't open on this computer",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Open Rosa and Maya" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "All projects" }),
    ).toBeInTheDocument();
  });

  it("names the episode the link is for from the address, never its path", () => {
    window.history.replaceState(
      null,
      "",
      "/?project=%2Fx%2FSecret%2FRosa%2Fepisode.sharecut",
    );
    embed();
    const { container } = render(<App />);
    expect(container).toHaveTextContent(
      'The link is for "Rosa", but this computer is open on "Maya".',
    );
    expect(container).not.toHaveTextContent("Secret");
    expect(container.textContent).not.toContain("/");
    expect(screen.getAllByRole("main")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Open Maya" })).toHaveFocus();
  });

  it("says only what this computer is open on for a share key", () => {
    window.history.replaceState(null, "", "/?project=share:abc");
    embed();
    const { container } = render(<App />);
    expect(container).toHaveTextContent('This computer is open on "Maya".');
  });
});
