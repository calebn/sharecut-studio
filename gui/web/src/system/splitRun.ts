import { createContext } from "react";

export const SplitRunContext = createContext<(() => void) | null>(null);
