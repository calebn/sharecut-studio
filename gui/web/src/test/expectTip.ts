import { expect } from "vitest";
import { descriptions } from "./readableText";

/**
 * The element draws `text`, and assistive tech gets the same words from its description or its own text.
 */
export function expectTip(
  element: Element | null | undefined,
  text: unknown,
): void {
  expect(element ?? null).toHaveAttribute("data-tip", text);
  const drawn = element!.getAttribute("data-tip")!;
  const said = [...descriptions(element!), element!.textContent ?? ""];
  expect(said.join("\n"), `nothing says the tip "${drawn}"`).toContain(drawn);
}
