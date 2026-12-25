import { pickVideoPaths } from "../api";
import { HostPickButton, type HostPicked } from "./HostPickButton";

async function askForPaths(
  what: "files" | "folder",
): Promise<HostPicked<readonly string[]>> {
  const answer = await pickVideoPaths(what);
  return "paths" in answer ? { chosen: answer.paths } : answer;
}

/** Fills a path field with camera files, or a folder of them, from the file window. */
export function PickPathsButton({
  what,
  ...rest
}: {
  readonly what: "files" | "folder";
  readonly label: string;
  readonly busy: boolean;
  /** The answer starts a scan, which disables the button for a while. */
  readonly scansNext?: boolean;
  readonly onPicked: (paths: readonly string[]) => void;
}) {
  return <HostPickButton ask={() => askForPaths(what)} {...rest} />;
}
