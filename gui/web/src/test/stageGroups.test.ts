import { describe, expect, it } from "vitest";
import { sharedFileFor } from "../../scripts/stageGroups";

describe("the file a shared module lands in", () => {
  it.each([
    [["edit"], null],
    [["studio"], null],
    [["app", "studio", "review"], "app"],
    [["room", "studio", "record"], "room-shared"],
    [["room", "home", "studio"], "pages-shared"],
    [["home", "studio"], "home-shared"],
    [["studio", "edit"], "studio-shared"],
    [["review", "edit", "prepare"], "review-shared"],
    [["edit", "videoStudio"], "stages-shared"],
    [["studio", "hostStudio"], null],
    [["room", "hostStudio", "record"], "recording-shared"],
    [["hostStudio", "record"], "host-shared"],
  ] as const)("%j goes to %s", (users, file) => {
    expect(sharedFileFor(new Set(users))).toBe(file);
  });
});
