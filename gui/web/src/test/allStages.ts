import { loadAllStages } from "../stage/hosts/stageCode";

// `StageHost` fetches a stage when it opens; a test that imports this file finds every
// stage there from its first render. Mocks of a stage's modules still apply.
await loadAllStages();
