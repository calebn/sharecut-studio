import type { Preview } from "@storybook/react-vite";
import { createElement } from "react";
import { expect } from "storybook/test";
import "../src/styles/daw.css";
import "../src/stage/edit/script/registerTranscriptSelectionFollower";
import { THEME_OPTIONS, THEME_STORAGE_KEY } from "../src/hooks/useTheme";
import { themePreferenceFromGlobals } from "../src/storybook/docsThemeGlobal";
import { StudioDocsContainer } from "../src/storybook/StudioDocsContainer";
import { StudioStoryTheme } from "../src/storybook/StudioStoryTheme";
import { gateMatchers } from "../src/test/gateMatchers";
import { releasePointerFocus } from "../src/ui/focusTarget";
import { pressOncePerHold } from "../src/ui/pressOnce";
import { installTooltips } from "../src/ui/tooltip";
import { writeLocal } from "../src/utils/storage";

installTooltips();
releasePointerFocus();
pressOncePerHold();
expect.extend(gateMatchers);

const preview: Preview = {
  parameters: {
    controls: { matchers: { color: /(background|color)$/i, date: /Date$/i } },
    backgrounds: { disable: true },
    docs: { container: StudioDocsContainer },
    a11y: {
      options: {
        runOnly: {
          type: "tag",
          values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
        },
      },
    },
  },
  initialGlobals: { theme: "system" },
  globalTypes: {
    theme: {
      name: "Theme",
      description:
        "Light / dark / system Studio theme (sets data-theme on <html>; docs pages follow it)",
      toolbar: {
        icon: "paintbrush",
        items: THEME_OPTIONS.map((t) => ({ value: t.id, title: t.label })),
        dynamicTitle: true,
      },
    },
  },
  // The app's theme hook re-applies the stored preference when it mounts, so
  // the toolbar choice has to be the stored one or shell stories lose it.
  beforeEach: ({ globals }) => {
    writeLocal(THEME_STORAGE_KEY, themePreferenceFromGlobals(globals));
  },
  decorators: [
    (Story, context) => {
      return createElement(
        StudioStoryTheme,
        { preference: themePreferenceFromGlobals(context.globals) },
        createElement(Story),
      );
    },
  ],
};

export default preview;
