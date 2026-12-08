import type { Fix } from "../../types/feedView";
import { FeedBench, type FeedBenchProps } from "./FeedBench";
import { useFeed } from "./useFeed";

type Props = Omit<FeedBenchProps, "data"> & {
  /** The host's project path, or a share key. */
  projectPath: string;
  /** Reload when this changes, such as the project's history head or the finish of an export. */
  refreshKey?: string;
  /** A command only the host's app can run, such as exporting. */
  onCommand?: (fix: Fix) => void;
};

/** The Podcast listing on the real service: loads it, sends each edit and the write, and shows what the service answers. */
function FeedBody({ projectPath, refreshKey, onCommand, ...bench }: Props) {
  const data = useFeed(projectPath, {
    access: bench.access,
    refreshKey,
    onCommand,
  });
  return <FeedBench data={data} {...bench} />;
}

export function FeedPanel(props: Props) {
  return <FeedBody key={props.projectPath} {...props} />;
}
