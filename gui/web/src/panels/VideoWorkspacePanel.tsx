import { type ReactNode, useId } from "react";
import {
  useVideoWorkspace,
  type VideoWorkspaceModel,
  type VideoWorkspaceTabId,
} from "../hooks/useVideoWorkspace";
import { useModels } from "../models";
import { useDaw } from "../state/useDaw";
import { Button } from "../ui";
import { Tab, TabList } from "../ui/Tabs";
import { VideoExportPanel } from "./VideoExportPanel";
import { VideoIngestPanel } from "./VideoIngestPanel";
import { VideoMonitor } from "./VideoMonitor";
import { VideoMultipartPanel } from "./VideoMultipartPanel";
import { VideoNativeCapturePanel } from "./VideoNativeCapturePanel";
import { VideoOverlaysPanel } from "./VideoOverlaysPanel";
import { VideoReframePanel } from "./VideoReframePanel";
import { VideoSegmentLandingPanel } from "./VideoSegmentLandingPanel";

const WORKSPACE_LABEL = "Video studio";

export type VideoWorkspacePanelProps = {
  readonly initialTab?: VideoWorkspaceTabId;
  readonly renderPanel?: (tab: VideoWorkspaceTabId) => ReactNode;
};

function renderDefaultPanel(
  tab: VideoWorkspaceTabId,
  onSelectTab: (tab: VideoWorkspaceTabId) => void,
): ReactNode {
  switch (tab) {
    case "monitor":
      return (
        <VideoMonitor
          emptyFallback={
            <div className="video-workspace-empty">
              <h4 className="video-workspace-empty-title">
                No video cameras yet
              </h4>
              <p className="video-workspace-empty-copy">
                Add or link a camera in Cameras to preview video here.
              </p>
              <div>
                <Button onClick={() => onSelectTab("cameras")}>
                  Open Cameras
                </Button>
              </div>
            </div>
          }
        />
      );
    case "cameras":
      return <VideoIngestPanel />;
    case "reframe":
      return <VideoReframePanel />;
    case "overlays":
      return <VideoOverlaysPanel />;
    case "export":
      return <VideoExportPanel />;
    case "segments":
      return <VideoSegmentLandingPanel />;
    case "multipart":
      return <VideoMultipartPanel />;
    case "capture":
      return <VideoNativeCapturePanel />;
  }
}

export function VideoWorkspacePanelView({
  model,
  renderPanel,
}: {
  readonly model: VideoWorkspaceModel;
  readonly renderPanel?: (tab: VideoWorkspaceTabId) => ReactNode;
}) {
  const baseId = useId();
  const panelId = `${baseId}-panel`;
  const tabId = (id: VideoWorkspaceTabId) => `${baseId}-tab-${id}`;
  const activeTabId = tabId(model.activeTab);

  return (
    <section className="video-workspace-panel" aria-label={WORKSPACE_LABEL}>
      <div className="video-workspace-header">
        <h3 className="video-workspace-title">{WORKSPACE_LABEL}</h3>
      </div>

      <TabList label={WORKSPACE_LABEL} className="video-workspace-tablist">
        {model.tabs.map((tab) => (
          <Tab
            key={tab.id}
            id={tabId(tab.id)}
            panelId={panelId}
            selected={model.activeTab === tab.id}
            onClick={() => model.selectTab(tab.id)}
          >
            {tab.label}
          </Tab>
        ))}
      </TabList>

      <div
        role="tabpanel"
        id={panelId}
        aria-labelledby={activeTabId}
        className="video-workspace-tabpanel"
      >
        {renderPanel
          ? renderPanel(model.activeTab)
          : renderDefaultPanel(model.activeTab, model.selectTab)}
      </div>
    </section>
  );
}

function VideoWorkspacePanelHost({
  projectPath,
  initialTab,
  renderPanel,
}: {
  readonly projectPath: string;
  readonly initialTab?: VideoWorkspaceTabId;
  readonly renderPanel?: (tab: VideoWorkspaceTabId) => ReactNode;
}) {
  const model = useVideoWorkspace({
    enabled: true,
    projectPath,
    initialTab,
  });
  return <VideoWorkspacePanelView model={model} renderPanel={renderPanel} />;
}

/**
 * Host-only `PODCAST_VIDEO`-gated Studio Video Workspace shell (`VID-08`
 * Slice 3/4): lazily mounts only the active video tab panel and renders `null`
 * with zero network calls when video is disabled, for guests, or on Home.
 */
export function VideoWorkspacePanel({
  initialTab,
  renderPanel,
}: VideoWorkspacePanelProps) {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const hasProject = useDaw((s) => s.project !== null);
  const projectPath = useDaw((s) => s.projectPath);
  const cleanPath = projectPath.trim();
  const hostActive =
    video &&
    guestMode === null &&
    hasProject &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");

  return hostActive ? (
    <VideoWorkspacePanelHost
      projectPath={cleanPath}
      initialTab={initialTab}
      renderPanel={renderPanel}
    />
  ) : null;
}
