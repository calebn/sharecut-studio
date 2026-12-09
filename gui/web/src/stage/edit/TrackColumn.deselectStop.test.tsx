import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { TrackColumn } from "./TrackColumn";

describe("TrackColumn deselect bar keyboard", () => {
  it("is not a Tab stop and is still named for pointer and screen reader use", () => {
    const initial = minimalProject({
      tracks: [
        sampleTrack({ id: "host", label: "Host" }),
        sampleTrack({ id: "guest", label: "Guest" }),
      ],
    });
    useDawStore.getState().hydrate("/tmp/p.json", initial);
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={initial}>
        <TrackColumn />
      </DawProvider>,
    );
    const bar = screen.getByRole("button", { name: "Deselect all tracks" });
    expect(bar).toHaveAttribute("tabindex", "-1");
  });
});
