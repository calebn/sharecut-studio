import { test } from "@playwright/test";
import { postDocumentCommand } from "../e2e/documentCommand";
import {
  checkMixGeometry,
  checkNativeMixEdits,
  LONG_MIX_NAME,
  openPhoneMix,
  SHORT_MIX_NAME,
} from "../e2e/phoneMix";
import { checkPhoneMixFocus } from "../e2e/phoneMixFocus";
import { withShareableProject } from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";

test("phone Mix native edits and touch geometry across engines", async ({
  page,
  browserName,
}, info) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await checkNativeMixEdits(page, projectPath);
    for (const label of [LONG_MIX_NAME, SHORT_MIX_NAME])
      await postDocumentCommand(
        page,
        "mix-geometry",
        "AddTrack",
        { label },
        projectPath,
      );
    await openPhoneMix(page);
    await checkMixGeometry(page, info, {
      suite: "compat",
      engine: browserName,
    });
  });
  await checkPhoneMixFocus(
    page,
    info,
    browserName === "webkit" ? "Alt+Tab" : "Tab",
  );
});
