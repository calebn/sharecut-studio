import { createContext, type Ref } from "react";

/**
 * What the open bench asks of the section it shows: the section's own heading
 * becomes the bench title (its ref and wording), and sections nested in
 * it step down a level.
 */
export type BenchHeading = {
  level: 2 | 3;
  ref?: Ref<HTMLHeadingElement>;
  title?: string;
};

export const DeliverBenchHeading = createContext<BenchHeading | null>(null);

export const NESTED_HEADING: BenchHeading = { level: 3 };
