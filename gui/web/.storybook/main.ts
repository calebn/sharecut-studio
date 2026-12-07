import type { StorybookConfig } from "@storybook/react-vite";

const config: StorybookConfig = {
  stories: ["../src/**/*.mdx", "../src/**/*.stories.@(ts|tsx)"],
  storySorts: [
    {
      order: [
        "Style guide",
        "System",
        "Stages",
        "Atoms",
        "Molecules",
        "Organisms",
        "Templates",
      ],
    },
  ],
  addons: ["@storybook/addon-docs", "@storybook/addon-a11y"],
  framework: {
    name: "@storybook/react-vite",
    options: {},
  },
};

export default config;
