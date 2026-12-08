import { createContext, type Ref } from "react";

export type BenchHeading = {
  level: 2 | 3;
  ref?: Ref<HTMLHeadingElement>;
  title?: string;
};

export const DeliverBenchHeading = createContext<BenchHeading | null>(null);

export const NESTED_HEADING: BenchHeading = { level: 3 };
