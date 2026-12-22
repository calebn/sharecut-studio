import { type ReactNode, useId } from "react";
import { seekTransport } from "../commands/seek";
import {
  useVideoWorkspace,
  type VideoWorkspaceModel,
  type VideoWorkspaceTabId,
} from "../hooks/useVideoWorkspace";
import { Button } from "../ui";
import { Tab, TabList } from "../ui/Tabs";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoExportPanel } from "./VideoExportPanel";
import { VideoIngestPanel } from "./VideoIngestPanel";
import { VideoMonitor } from "./VideoMonitor";
import { VideoMultipartPanel } from "./VideoMultipartPanel";
import { VideoNativeCapturePanel } from "./VideoNativeCapturePanel";
import { VideoOverlaysPanel } from "./VideoOverlaysPanel";
import { VideoProgramPanel } from "./VideoProgramPanel";
import { VideoReframePanel } from "./VideoReframePanel";
import { VideoSegmentLandingPanel } from "./VideoSegmentLandingPanel";

const WORKSPACE_LABEL = "Video studio";

export type VideoWorkspacePanelProps = {
  readonly initialTab?: VideoWorkspaceTabId;
  readonly renderPanel?: (tab: VideoWorkspaceTabId) => ReactNode;
};

function renderEmptyCamerasFallback(
  copy: string,
  onOpenCameras: () => void,
): ReactNode {
  return (
    <div className="video-workspace-empty">
      <h4 className="video-workspace-empty-title">No video cameras yet</h4>
      <p className="video-workspace-empty-copy">{copy}</p>
      <div>
        <Button onClick={onOpenCameras}>Open Cameras</Button>
      </div>
    </div>
  );
}

function renderDefaultPanel(model: VideoWorkspaceModel): ReactNode {
  switch (model.activeTab) {
    case "monitor":
      return (
        <VideoMonitor
          initialCameraId={model.focusedCameraId}
          startOnCamera={model.monitorsCamera}
          onSelectCamera={model.selectCamera}
          onOpenReframe={(cameraId, shotId) =>
            shotId === undefined
              ? model.openReframeForCamera(cameraId)
              : model.openReframeForShot(shotId, cameraId)
          }
          emptyFallback={renderEmptyCamerasFallback(
            "Add or link a camera in Cameras to preview video here.",
            () => model.selectTab("cameras"),
          )}
        />
      );
    case "cameras":
      return (
        <VideoIngestPanel
          onOpenReframe={model.openReframeForCamera}
          onOpenMonitor={model.openMonitorForCamera}
        />
      );
    case "program":
      return (
        <VideoProgramPanel
          onOpenReframe={model.openReframeForShot}
          onOpenMonitor={(cameraId) => {
            model.selectCamera(cameraId);
            model.selectTab("monitor");
          }}
        />
      );
    case "reframe":
      return (
        <VideoReframePanel
          initialCameraId={model.focusedCameraId}
          initialShotId={model.focusedShotId}
          onSelectCamera={model.selectCamera}
          onSelectShot={model.selectShot}
          emptyFallback={renderEmptyCamerasFallback(
            "Add or link a camera in Cameras to crop framing and captions.",
            () => model.selectTab("cameras"),
          )}
        />
      );
    case "overlays":
      return (
        <VideoOverlaysPanel
          onPreviewInMonitor={(seekSec) => {
            void seekTransport(seekSec, null);
            model.selectTab("monitor");
          }}
          emptyFallback={renderEmptyCamerasFallback(
            "Add or link a camera in Cameras to author overlays and lower thirds.",
            () => model.selectTab("cameras"),
          )}
        />
      );
    case "export":
      return (
        <VideoExportPanel
          emptyFallback={renderEmptyCamerasFallback(
            "Add or link a camera in Cameras to export framed video.",
            () => model.selectTab("cameras"),
          )}
        />
      );
    case "segments":
      return (
        <VideoSegmentLandingPanel
          initialCameraId={model.focusedCameraId}
          onSelectCamera={model.selectCamera}
          onOpenMonitor={model.openMonitorForCamera}
          onOpenReframe={model.openReframeForCamera}
          emptyFallback={renderEmptyCamerasFallback(
            "Add or link a camera in Cameras to inspect landed video segments.",
            () => model.selectTab("cameras"),
          )}
        />
      );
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
        {renderPanel ? renderPanel(model.activeTab) : renderDefaultPanel(model)}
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
  const hostPath = useHostVideoProjectPath();

  return hostPath !== null ? (
    <VideoWorkspacePanelHost
      projectPath={hostPath}
      initialTab={initialTab}
      renderPanel={renderPanel}
    />
  ) : null;
}
