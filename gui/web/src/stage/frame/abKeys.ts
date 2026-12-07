import { ariaKeyShortcutsFor } from "../../keymap/registry";
import type { PlayerProps } from "../../system/Player";
import { chordOf, VERBS } from "../../system/verbs";
import type { StageId } from "../../types/stage";

const reviewKey = (id: "hearBefore" | "hearAfter") => {
  const spec = VERBS.find((verb) => verb.id === id)?.keys[0];
  return spec ? chordOf(spec) : undefined;
};

export interface AbKeyFacts {
  reviewCanHear: boolean;
  suggestionSelected: boolean;
}

export function abKeysOf(
  stage: StageId,
  facts: AbKeyFacts,
): PlayerProps["abKeys"] {
  if (stage === "edit" && !facts.suggestionSelected)
    return { a: ariaKeyShortcutsFor("transport.hearOriginal") };
  if (stage === "review" && facts.reviewCanHear)
    return { a: reviewKey("hearBefore"), b: reviewKey("hearAfter") };
  return undefined;
}
