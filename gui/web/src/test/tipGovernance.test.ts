import { describe, expect, it } from "vitest";
import { sourceFiles } from "./sourceFiles";
import { tipViolations } from "./tipGovernance";

const isProduct = (rel: string) =>
  !/\.(test|stories)\.tsx?$/.test(rel) && !rel.startsWith("test/");

describe("tooltip governance", () => {
  it("finds no native tooltip or stray tip attribute in product source", () => {
    const files = [...sourceFiles()].filter(({ rel }) => isProduct(rel));
    expect(files.length).toBeGreaterThan(100);
    expect(files.flatMap(({ rel, text }) => tipViolations(rel, text))).toEqual(
      [],
    );
  }, 30_000);

  it.each([
    ['<div title="x" />', "no title on a host element"],
    ['<div {...{ title: "x" }} />', "no title on a host element"],
    ["<svg><title>x</title></svg>", "no <title> element"],
    ['<div data-tip="x" />', "data-tip is written only by tip()"],
    ['<div aria-description="x" />', "no aria-description"],
    ['const a = { "data-tip": "x" };', "data-tip is written only by tip()"],
    ['const a = { "aria-description": "x" };', "no aria-description"],
    ['element.title = "x";', "no .title assignment"],
    ['node.setAttribute("title", "x");', 'no setAttribute("title")'],
    [
      'node.setAttribute("data-tip", "x");',
      "data-tip is written only by tip()",
    ],
    [
      '<i {...tip("x")} aria-describedby={id} />',
      "tip() goes after any describedby",
    ],
    ['<i {...tip("x")} {...note.describedBy} />', "tip() goes after any"],
    [
      "<i aria-describedby={id} {...gateProps(reason, {})} />",
      "gateProps() takes the describedby as own",
    ],
    [
      '<i {...gateProps(reason, {}, { tip: "x" })} aria-describedby={id} />',
      "tip() goes after any describedby",
    ],
    ['<div {...(a ? { title: "x" } : {})} />', "no title on a host element"],
    ['<div {...(a && { title: "x" })} />', "no title on a host element"],
  ])("rejects %s", (sample, rule) => {
    expect(tipViolations("a.tsx", sample).join("\n")).toContain(rule);
  });

  it.each([
    '<iframe title="x" />',
    '<Card title="x" />',
    'document.title = "x";',
    'chapter.title = "x";',
    '<i aria-describedby={id} {...tip("x", { "aria-describedby": id })} />',
    '<i {...tip("x")} {...gateProps(reason, {}, { tip: "x" })} />',
    '<i aria-describedby={id} {...gateProps(reason, { "aria-describedby": id })} />',
  ])("allows %s", (sample) => {
    expect(tipViolations("a.tsx", sample)).toEqual([]);
  });

  it("lets ui/tip.ts write data-tip", () => {
    expect(
      tipViolations("ui/tip.ts", 'const a = { "data-tip": text };'),
    ).toEqual([]);
  });
});
