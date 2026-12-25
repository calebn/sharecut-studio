import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { execute } from "../commands/execute";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { partial, rule } from "../test/cssRules";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { TrackMix } from "./TrackMix";
import { SAVED_MUTE_READ_ONLY_NOTE } from "./trackMuteCopy";

vi.mock("../commands/execute", () => ({
  execute: vi.fn(async () => ({ status: "ok" })),
}));
const tracks = [
  sampleTrack({ id: "mira", label: "Mira voice", fader_db: -3, gain_db: -2 }),
  sampleTrack({ id: "music", label: "", role: "music", muted: true }),
];
function setup(
  guestMode: string | null = null,
  capabilities: string[] | null = null,
) {
  return render(
    <DawProvider
      projectPath={guestMode ? "share:fixture" : "/tmp/p.json"}
      initialProject={minimalProject({ tracks })}
      guestMode={guestMode}
      shareCapabilities={capabilities}
    >
      <TrackMix />
    </DawProvider>,
  );
}
describe("TrackMix volume envelope", () => {
  beforeEach(() => {
    useDawStore.setState({ playheadSec: 0 });
  });

  function setupWithEnvelope() {
    const project = minimalProject({
      tracks,
      envelopes: [
        {
          track_id: "mira",
          parameter: "volume",
          points: [
            { id: "a", time: 0, value: 1 },
            { id: "b", time: 10, value: 0.5 },
          ],
        },
      ],
    });
    useDawStore.getState().hydrate("/tmp/p.json", project);
    return render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <TrackMix />
      </DawProvider>,
    );
  }

  it("shows what a track with an envelope plays at, following the playhead", () => {
    setupWithEnvelope();
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Plays at −5.0 dB");
    expect(rows[1]).not.toHaveTextContent("Plays at");
    act(() => useDawStore.setState({ playheadSec: 10 }));
    expect(rows[0]).toHaveTextContent("Plays at −11.0 dB");
  });

  it("follows a dragged fader and holds the last envelope point", () => {
    setupWithEnvelope();
    const rows = screen.getAllByRole("listitem");
    const field = screen.getByRole("spinbutton", { name: "Volume Mira voice" });
    fireEvent.pointerDown(field, { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(field, { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(field, { clientX: 104, pointerId: 1 });
    expect(rows[0]).toHaveTextContent("Plays at −8.0 dB");
    act(() => useDawStore.setState({ playheadSec: 100 }));
    expect(rows[0]).toHaveTextContent("Plays at −14.0 dB");
  });
});

describe("TrackMix", () => {
  beforeEach(() => {
    vi.mocked(execute).mockClear();
    useDawStore.setState({ soloTracks: {}, viewerMute: {}, selection: null });
  });
  it("renders project order, fallback names, lane identity and saved volume", async () => {
    const view = setup();
    const rows = within(
      screen.getByRole("list", { name: "Track mix" }),
    ).getAllByRole("listitem");
    expect(
      rows.map((row) => row.querySelector(".track-mix-name")?.textContent),
    ).toEqual(["Mira voice", "music"]);
    expect(first(rows).querySelector(".track-mix-identity")).toHaveTextContent(
      "MV",
    );
    expect(at(rows, 1).style.getPropertyValue("--track-identity-color")).toBe(
      "var(--color-clip-music)",
    );
    expect(
      screen.getByRole("spinbutton", { name: "Volume Mira voice" }),
    ).toHaveAttribute("aria-valuenow", "-3");
    expect(screen.getByRole("button", { name: "Mute music" })).toHaveAttribute(
      "data-mute-state",
      "saved",
    );
    await expectNoA11yViolations(view.container);
  });
  it("orders each row name, Mute, Solo, Volume so the phone name can sit on its own line", () => {
    setup();
    const row = first(
      within(screen.getByRole("list", { name: "Track mix" })).getAllByRole(
        "listitem",
      ),
    );
    const name = row.querySelector(".track-mix-name") as HTMLElement;
    const sequence = [
      name,
      within(row).getByRole("button", { name: "Mute Mira voice" }),
      within(row).getByRole("button", { name: "Solo Mira voice" }),
      within(row).getByRole("spinbutton", { name: "Volume Mira voice" }),
    ];
    for (const [i, next] of sequence.slice(1).entries())
      expect(
        at(sequence, i).compareDocumentPosition(next) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
  });
  it("explains a saved mute a guest cannot change and ties the button to it", () => {
    setup("view", []);
    const reason = screen.getByText(SAVED_MUTE_READ_ONLY_NOTE);
    expect(reason).toBeVisible();
    expect(screen.getByRole("button", { name: "Mute music" })).toHaveAttribute(
      "aria-describedby",
      reason.id,
    );
    expect(
      screen.getByRole("button", { name: "Mute Mira voice" }),
    ).not.toHaveAccessibleDescription(SAVED_MUTE_READ_ONLY_NOTE);
  });
  it("shows an editor no saved mute note", () => {
    setup();
    expect(screen.queryByText(SAVED_MUTE_READ_ONLY_NOTE)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Mute music" }),
    ).not.toHaveAccessibleDescription(SAVED_MUTE_READ_ONLY_NOTE);
  });
  it("targets row IDs without changing inspector selection", async () => {
    setup();
    await userEvent.click(screen.getByRole("button", { name: "Mute music" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Solo Mira voice" }),
    );
    const field = screen.getByRole("spinbutton", { name: "Volume Mira voice" });
    fireEvent.pointerDown(field, { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(field, { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(field, { clientX: 104, pointerId: 1 });
    expect(execute).toHaveBeenCalledTimes(2);
    fireEvent.pointerUp(field, { pointerId: 1 });
    expect(vi.mocked(execute).mock.calls).toEqual([
      ["track.muteToggle", { trackId: "music" }, { skipWhen: true }],
      ["track.soloToggle", { trackId: "mira" }, { skipWhen: true }],
      ["track.setVolume", { trackId: "mira", db: -6 }, { skipWhen: true }],
    ]);
    expect(useDawStore.getState().selection).toBeNull();
  });
  it.each(["view", "comment", "edit"])(
    "uses actual capabilities for %s volume access",
    async (guestMode) => {
      const view = setup(guestMode, ["view"]);
      const slider = screen.getByRole("spinbutton", {
        name: "Volume Mira voice",
      });
      expect(slider).toHaveAttribute("aria-readonly", "true");
      expect(
        screen.getByText(/Only the host and editors can change volume/),
      ).toBeVisible();
      expect(slider).toHaveAccessibleDescription(
        /Only the host and editors can change volume/,
      );
      expect(
        screen.getByRole("button", { name: "Mute music" }),
      ).toHaveAttribute("aria-disabled", "true");
      expect(screen.getByText(/Shared playback uses Full mix/)).toBeVisible();
      act(() => useDawStore.setState({ shareCapabilities: ["view", "edit"] }));
      expect(slider).not.toHaveAttribute("aria-readonly");
      expect(
        screen.getByRole("button", { name: "Mute music" }),
      ).not.toHaveAttribute("aria-disabled");
      slider.focus();
      fireEvent.keyDown(slider, { key: "ArrowUp" });
      expect(execute).toHaveBeenCalledWith(
        "track.setVolume",
        { trackId: "mira", db: -2.5 },
        { skipWhen: true },
      );
      await expectNoA11yViolations(view.container);
    },
  );
  it("preserves saved, local listen and implied mute precedence", () => {
    setup("view", ["view"]);
    act(() =>
      useDawStore.setState({
        soloTracks: { music: true },
        viewerMute: { music: true },
      }),
    );
    expect(screen.getByRole("button", { name: "Mute music" })).toHaveAttribute(
      "data-mute-state",
      "saved",
    );
    expect(
      screen.getByRole("button", { name: "Mute Mira voice" }),
    ).toHaveAttribute("data-mute-state", "implied");
    act(() => useDawStore.setState({ viewerMute: { mira: true } }));
    expect(
      screen.getByRole("button", { name: "Mute Mira voice" }),
    ).toHaveAttribute("data-mute-state", "listen");
    expect(screen.getByRole("button", { name: "Solo music" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
  it("moves focus to the soloed track's S button when the Mix chip is activated", async () => {
    setup();
    act(() => useDawStore.setState({ soloTracks: { music: true } }));
    const chip = screen.getByRole("button", { name: "Solo on · Clear solo" });
    chip.focus();
    await userEvent.keyboard("{Enter}");
    expect(execute).toHaveBeenCalledWith(
      "track.clearSolo",
      {},
      { skipWhen: true },
    );
    expect(screen.getByRole("button", { name: "Solo music" })).toHaveFocus();
  });
  it("dims rows nobody hears, dashes only-you rows, and offers Clear solo", async () => {
    const view = setup();
    const rowClasses = () =>
      within(screen.getByRole("list", { name: "Track mix" }))
        .getAllByRole("listitem")
        .map((row) => row.className);
    expect(rowClasses()).toEqual(["track-mix-row", "track-mix-row muted"]);
    expect(screen.queryByRole("button", { name: /Clear solo/ })).toBeNull();

    act(() => useDawStore.setState({ soloTracks: { music: true } }));
    expect(rowClasses()).toEqual([
      "track-mix-row mute-implied",
      "track-mix-row muted",
    ]);
    await userEvent.click(
      screen.getByRole("button", { name: "Solo on · Clear solo" }),
    );
    expect(execute).toHaveBeenCalledWith(
      "track.clearSolo",
      {},
      { skipWhen: true },
    );
    const css = partial("track-mix.css");
    expect(rule(css, ".track-mix-row:is(.muted, .mute-implied)")).toMatch(
      /background:\s*var\(--color-track-muted\)/,
    );
    const tile = rule(
      css,
      ".track-mix-row:is(.muted, .mute-implied) .track-mix-identity",
    );
    expect(tile).toMatch(/outline:\s*1px solid var\(--track-identity-color\)/);
    expect(tile).not.toMatch(/opacity:/);
    expect(
      rule(
        css,
        ".track-mix-row:is(.mute-listen, .mute-implied) .track-mix-identity",
      ).trim(),
    ).toBe("outline-style: dashed;");
    await expectNoA11yViolations(view.container);
  });
  it("distinguishes loading from an empty loaded project", async () => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
    const view = render(<TrackMix />);
    expect(screen.getByLabelText("Loading tracks")).toHaveAttribute(
      "aria-busy",
      "true",
    );
    act(() => useDawStore.getState().setProject(minimalProject()));
    expect(
      screen.getByText("No tracks yet. Add or import audio from More."),
    ).toBeVisible();
    expect(screen.queryByLabelText("Loading tracks")).toBeNull();
    await expectNoA11yViolations(view.container);
  });
});
