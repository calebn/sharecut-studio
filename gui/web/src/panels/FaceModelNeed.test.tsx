import { act, render, screen } from "@testing-library/react";
import { useState } from "react";
import { expect, it, vi } from "vitest";
import { ModelsContext } from "../models/useModels";
import {
  modelRow,
  modelStatus,
  modelsApi,
  registryRows,
} from "../test/renderWithModels";
import { FACE_MODEL } from "../test/videoReframeFixtures";
import { FaceModelNeed } from "./FaceModelNeed";

it("shows Get for the face model and runs the auto-frame again once it is here", async () => {
  const again = vi.fn();
  const ask = { model: FACE_MODEL, again };
  let install = () => undefined as void;
  function Harness() {
    const [installed, setInstalled] = useState(false);
    const [, reread] = useState(0);
    install = () => setInstalled(true);
    const api = modelsApi({
      status: modelStatus([
        ...registryRows(),
        modelRow({
          id: "video-faces",
          label: FACE_MODEL.label,
          purpose: FACE_MODEL.purpose,
          tier: "recommended",
          size: FACE_MODEL.size,
          size_bytes: FACE_MODEL.sizeBytes,
          state: installed ? "installed" : "missing",
        }),
      ]),
    });
    api.refresh = vi.fn(async () => reread((n) => n + 1));
    return (
      <ModelsContext.Provider value={api}>
        <FaceModelNeed ask={ask} />
      </ModelsContext.Provider>
    );
  }
  await act(async () => {
    render(<Harness />);
  });
  expect(screen.getByText(/the face finder/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Get/ })).toBeEnabled();
  expect(again).not.toHaveBeenCalled();
  await act(async () => install());
  expect(again).toHaveBeenCalledOnce();
});

it("shows nothing without a stopped auto-frame", () => {
  const { container } = render(<FaceModelNeed ask={null} />);
  expect(container).toBeEmptyDOMElement();
});
