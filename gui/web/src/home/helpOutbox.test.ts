import { expect, it } from "vitest";
import { formatReportDate } from "./helpOutbox";

it("dates a report by the day it is here", () => {
  for (const hour of [0, 23])
    expect(formatReportDate(new Date(2031, 3, 9, hour, 30).toISOString())).toBe(
      "2031-04-09",
    );
  expect(formatReportDate("soon")).toBe("soon");
});
