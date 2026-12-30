import { expect, it } from "vitest";
import { whenText } from "./whenText";

const NOW = new Date(2027, 0, 2, 12, 0);

it("adds the day when it isn't today, and the year when it isn't this one", () => {
  expect(whenText(new Date(2027, 0, 2, 9, 5), NOW)).toBe("9:05 AM");
  expect(whenText(new Date(2027, 0, 1, 9, 5), NOW)).toBe("Jan 1, 9:05 AM");
  expect(whenText(new Date(2026, 11, 31, 21, 5), NOW)).toBe(
    "Dec 31, 2026, 9:05 PM",
  );
});
