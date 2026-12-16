import { createContext } from "react";

export type DockNameMode = "shown" | "bare" | "hidden";

export const DockNameContext = createContext<DockNameMode>("shown");
