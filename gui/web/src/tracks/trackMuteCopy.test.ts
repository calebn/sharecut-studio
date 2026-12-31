import { describe, expect, it } from "vitest";
import type { MuteState } from "../utils/audio";
import {
  MUTE_GLYPH,
  muteAnnouncement,
  muteButtonLabel,
  muteButtonTitle,
  SAVED_MUTE_READ_ONLY,
  SOLO_GLYPH,
  soloButtonLabel,
  soloButtonTitle,
  soloPillCopy,
} from "./trackMuteCopy";

describe("trackMuteCopy", () => {
  it("names the M and S buttons after the track", () => {
    expect(muteButtonLabel("Caleb")).toBe("Mute Caleb");
    expect(soloButtonLabel("Caleb")).toBe("Solo Caleb");
  });

  it("formats live-region mute announcements for mix and listen-only scopes", () => {
    expect(
      muteAnnouncement([{ id: "host", label: "Caleb" }], true, "mix"),
    ).toBe("Caleb muted in the mix.");
    const three = [{ id: "a" }, { id: "b" }, { id: "c" }];
    expect(muteAnnouncement(three, true, "mix")).toBe(
      "3 tracks muted in the mix.",
    );
    expect(
      muteAnnouncement([{ id: "host", label: "Caleb" }], false, "mix"),
    ).toBe("Caleb unmuted in the mix.");
    expect(
      muteAnnouncement([{ id: "music", label: "  " }], true, "listen"),
    ).toBe("music muted for you only.");
    expect(
      muteAnnouncement([{ id: "music", label: undefined }], false, "listen"),
    ).toBe("music unmuted for you only.");
  });

  it("starts each accessible name with the visible glyph (label in name)", () => {
    expect(muteButtonLabel("Caleb").startsWith(MUTE_GLYPH)).toBe(true);
    expect(soloButtonLabel("Caleb").startsWith(SOLO_GLYPH)).toBe(true);
  });

  const states: MuteState[] = ["saved", "listen", "implied", "off"];

  it.each(
    states.flatMap((state) => [
      [state, true] as const,
      [state, false] as const,
    ]),
  )(
    "gives %s (editsMix=%s) a title starting with the action",
    (state, editsMix) => {
      const title = muteButtonTitle(state, editsMix, "M");
      if (state === "saved" && !editsMix) {
        expect(title).toBe(SAVED_MUTE_READ_ONLY);
        return;
      }
      expect(
        title.startsWith("Mute (M)") || title.startsWith("Unmute (M)"),
      ).toBe(true);
    },
  );

  it("leads with the shortcut before what the state means", () => {
    expect(muteButtonTitle("saved", true, "M")).toBe(
      "Unmute (M). Muted in the mix, for everyone and every export",
    );
    expect(muteButtonTitle("saved", false, "M")).toBe(SAVED_MUTE_READ_ONLY);
    expect(muteButtonTitle("listen", true, "M")).toBe(
      "Unmute (M). Muted for you only",
    );
    expect(muteButtonTitle("implied", true, "M")).toBe(
      "Mute (M). Not muted: silent because you soloed another track, and only you hear it that way",
    );
    expect(muteButtonTitle("off", true, "M")).toBe(
      "Mute (M). Mutes the track in the mix, for everyone",
    );
    expect(muteButtonTitle("off", false, "M")).toBe(
      "Mute (M). Mutes the track for you only",
    );
  });

  it("titles the solo button by soloed state", () => {
    expect(soloButtonTitle(false, "S")).toBe(
      "Solo (S). Solos the track for you only",
    );
    expect(soloButtonTitle(true, "S")).toBe("Unsolo (S). Soloed for you only");
  });
});

describe("soloPillCopy", () => {
  const TAIL = "Other tracks are silent for you only.";

  it("names a single track", () => {
    expect(soloPillCopy(["Rosa"], 0)).toEqual({
      label: "Rosa",
      detail: `Solo Rosa. ${TAIL}`,
    });
  });

  it("counts two and joins their names with and", () => {
    expect(soloPillCopy(["Rosa", "Sam"], 0)).toEqual({
      label: "2 tracks",
      detail: `Solo Rosa and Sam. ${TAIL}`,
    });
  });

  it("counts three and joins the names with commas and a last and", () => {
    expect(soloPillCopy(["Rosa", "Sam", "Lee"], 0)).toEqual({
      label: "3 tracks",
      detail: `Solo Rosa, Sam and Lee. ${TAIL}`,
    });
  });

  it("says solo is on when only ids with no track are soloed", () => {
    expect(soloPillCopy([], 1)).toEqual({
      label: "on",
      detail: `Solo on. ${TAIL}`,
    });
  });

  it("counts a stale id along with the named tracks", () => {
    expect(soloPillCopy(["Rosa"], 1)).toEqual({
      label: "2 tracks",
      detail: `Solo Rosa and 1 other track. ${TAIL}`,
    });
  });

  it("counts every id with no track, so label and detail agree", () => {
    expect(soloPillCopy(["Rosa", "Sam"], 3)).toEqual({
      label: "5 tracks",
      detail: `Solo Rosa, Sam and 3 other tracks. ${TAIL}`,
    });
  });

  it("says solo is on for several ids with no track", () => {
    expect(soloPillCopy([], 3).label).toBe("on");
  });
});
