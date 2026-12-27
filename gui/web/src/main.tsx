import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.tsx";
import { captureBootProjectFile } from "./desktop/openProjectFile";
import { initTheme } from "./hooks/useTheme";
import { seedLoadingClock } from "./stage/frame/loadingClock";
import { readBootName } from "./state/bootName";
import { releasePointerFocus } from "./ui/focusTarget";
import { pressOncePerHold } from "./ui/pressOnce";
import { installTooltips } from "./ui/tooltip";

initTheme();
installTooltips();
releasePointerFocus();
pressOncePerHold();
captureBootProjectFile();

// Read before the first render replaces what the server wrote there.
const root = document.getElementById("root")!;
const bootName = readBootName(root);
if (bootName !== null) seedLoadingClock(performance.now());

const bootRetry = root.querySelector("button[data-review-boot-retry]");
if (bootRetry && document.activeElement === bootRetry) {
  const handoff = new MutationObserver(() => {
    if (bootRetry.isConnected) return;
    handoff.disconnect();
    if (document.activeElement === document.body) {
      root.querySelector<HTMLButtonElement>(".sys-skeleton-retry")?.focus();
    }
  });
  handoff.observe(root, { childList: true });
}

createRoot(root).render(
  <StrictMode>
    <App bootName={bootName} />
  </StrictMode>,
);
