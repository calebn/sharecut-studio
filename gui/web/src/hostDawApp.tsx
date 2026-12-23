import { DawApp } from "./dawApp";
import { HostRecorder } from "./record/HostRecorder";

/** The studio on the host's own computer: `DawApp` with what a guest's download leaves out. */
export function HostDawApp() {
  return <DawApp HostRecorder={HostRecorder} />;
}
