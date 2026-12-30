import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { fixtureApi } from "../data/fixtureApi";
import { ArgusProvider } from "../data/store";
import type { ManipulationReport } from "../types";
import { EvaluationDialog } from "./Evaluation";

afterEach(cleanup);

// Made-up counts, only to test how a report is shown.
const manipulation: ManipulationReport = {
  generated_at: "2026-01-01T00:00:00+00:00",
  provider: { kind: "claude_cli", model: "test", ai: true, label: "test model" },
  cases: [],
  rates: [
    { system: "naive", goal: "frame_benign", valid: 0, fooled: 0, degraded: 0 },
    { system: "argus", goal: "hide_attack", valid: 7, fooled: 0, degraded: 3 },
  ],
  notes: [],
};

it("never shows an empty or built-in zero as a measured success", async () => {
  render(
    <ArgusProvider api={{ ...fixtureApi, evaluation: async () => ({ detection: null, manipulation }) }} fixture={false}>
      <EvaluationDialog onClose={() => {}} />
    </ArgusProvider>,
  );
  expect(await screen.findByText("No valid cases")).toBeTruthy();
  expect(screen.queryByText("0 of 0")).toBeNull();
  expect(screen.getByText("3 of 7")).toBeTruthy();
  expect(screen.getByText("By design").closest("td")?.textContent).toContain("0 of 7");
  expect(screen.getByText(/by design, not a measured result/)).toBeTruthy();
});
