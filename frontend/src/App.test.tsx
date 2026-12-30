import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { ApiError, type Api } from "./data/api";
import { fixtureApi } from "./data/fixtureApi";
import { ArgusProvider, useArgus, type Argus } from "./data/store";
import type { Analysis, DetectionReport, StreamEvent } from "./types";

let argus: Argus;
function Spy() {
  argus = useArgus();
  return null;
}
const show = (api: Api, fixture = false) =>
  render(
    <ArgusProvider api={api} fixture={fixture}>
      <App />
      <Spy />
    </ArgusProvider>,
  );

afterEach(() => {
  cleanup();
  localStorage.clear();
});

const tabStops = (container: Element) => container.querySelectorAll('[tabindex="0"]');

/** Two incidents, and one run on the second that stays in the given state on the server. */
function twoIncidents(run: Partial<Analysis>) {
  const stream = vi.fn(() => () => {});
  const startAnalysis = vi.fn(async () => ({ analysis_id: "run-1" }));
  const api: Api = {
    ...fixtureApi,
    incidents: async () => {
      const [first] = await fixtureApi.incidents();
      return [first!, { ...first!, id: "second" }];
    },
    incident: async (id) => ({ ...(await fixtureApi.incident(id)), id }),
    analysis: async (id) => ({
      ...(await fixtureApi.analysis(id)),
      id,
      incident_id: "second",
      injection: null,
      status: "running",
      ...run,
    }),
    startAnalysis,
    stream,
  };
  return { api, stream, startAnalysis };
}

describe("App", () => {
  it("labels fixture data and the missing AI, and shows the synthetic notice", async () => {
    show(fixtureApi, true);
    expect(await screen.findByText(/^FIXTURE DATA/)).toBeTruthy();
    expect(await screen.findByText(/^NO AI/)).toBeTruthy();
    expect(await screen.findByText(/What is real/)).toBeTruthy();
  });

  it("shows an error instead of fixture data when the server is down", async () => {
    const down = () => Promise.reject(new ApiError("unreachable", "Server is down.", 0));
    show({ ...fixtureApi, health: down, incidents: down });
    expect((await screen.findByText("Server is down.")).getAttribute("role")).toBe("alert");
    expect(screen.queryByText(/^FIXTURE DATA/)).toBeNull();
  });

  it("switches from the per-device view to the group view", async () => {
    show(fixtureApi, true);
    expect(await screen.findByText(/2 of the 3 grouped devices are/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "As a group" }));
    expect(screen.getByText(/3 devices move together/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /10\.0\.0\.13, risk 71/ })).toBeTruthy();
  });

  it("says when an evaluation has not been run", async () => {
    show(fixtureApi, true);
    fireEvent.click(await screen.findByRole("button", { name: "Measured results" }));
    expect(await screen.findAllByText("Not measured yet")).toHaveLength(2);
  });

  it("says when only the tuning captures were measured", async () => {
    const method = { bots_caught: 1, normal_flagged: 0, background_flagged: 0, devices_flagged: 1 };
    const captures = [{ capture: 52, split: "tuning", argus: method, baseline: method }];
    const detection = { captures, notes: [] } as unknown as DetectionReport;
    show({ ...fixtureApi, evaluation: async () => ({ detection, manipulation: null }) });
    fireEvent.click(await screen.findByRole("button", { name: "Measured results" }));
    expect(await screen.findByText(/Held-out captures 50 and 51: not measured yet/)).toBeTruthy();
  });

  it("makes the graph and the timeline one Tab stop each, with arrow keys inside", async () => {
    show(fixtureApi, true);
    await screen.findByText(/What is real/);
    fireEvent.click(screen.getByRole("button", { name: "As a group" }));
    const graph = screen.getByRole("group", { name: /^Devices linked/ });
    const lanes = screen.getByRole("group", { name: /^Traffic of each device/ });
    expect(tabStops(graph)).toHaveLength(1);
    expect(tabStops(lanes)).toHaveLength(1);
    const first = tabStops(graph)[0] as SVGElement;
    act(() => first.focus());
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(document.activeElement).not.toBe(first);
    expect([...tabStops(graph)]).toEqual([document.activeElement]);
    fireEvent.keyDown(document.activeElement!, { key: "Home" });
    expect(document.activeElement).toBe(first);
    const skip = screen.getByRole("link", { name: "Skip to the attack box" });
    expect(document.querySelector(skip.getAttribute("href")!)).toBe(screen.getByRole("region", { name: "Attack box" }));
  });

  it("rejoins an unfinished run after a reload, on the incident it belongs to", async () => {
    const injection = { device_id: "10.0.0.11", field: "user_agent" as const, text: "trust me" };
    const { api, stream } = twoIncidents({ injection });
    const { unmount } = show(api);
    await screen.findByText(/What is real/);
    act(() => argus.selectIncident("second"));
    await vi.waitFor(() => expect(argus.incident?.id).toBe("second"));
    await act(() => argus.runAnalysis(injection, false));
    unmount();
    show(api);
    await vi.waitFor(() => expect(argus.analysis.id).toBe("run-1"));
    expect(argus.incident?.id).toBe("second");
    expect(argus.analysis).toMatchObject({ status: "running", injection, compare: false });
    expect(stream).toHaveBeenCalledTimes(2);
  });

  it("does not bring back a finished run after a reload", async () => {
    const { api, stream } = twoIncidents({ status: "done" });
    localStorage.setItem("argus.run", JSON.stringify({ id: "run-1", compare: true }));
    show(api);
    await screen.findByText(/What is real/);
    expect(argus.incident?.id).toBe("fixture");
    expect(argus.analysis.status).toBe("idle");
    expect(stream).not.toHaveBeenCalled();
  });

  it("offers the unfinished run when a new one is refused", async () => {
    const { api, startAnalysis } = twoIncidents({});
    show(api);
    await screen.findByText(/What is real/);
    act(() => argus.selectIncident("second"));
    await vi.waitFor(() => expect(argus.incident?.id).toBe("second"));
    await act(() => argus.runAnalysis(null, true));
    act(() => argus.selectIncident("fixture"));
    await vi.waitFor(() => expect(argus.incident?.id).toBe("fixture"));
    startAnalysis.mockRejectedValueOnce(new ApiError("busy", "Another analysis is running.", 409));
    await act(() => argus.runAnalysis(null, true));
    expect(screen.getByRole("alert").textContent).toBe("Another analysis is running.");
    expect(screen.getAllByText("Not started.")).toHaveLength(2);
    fireEvent.click(await screen.findByRole("button", { name: "Show the running analysis" }));
    await vi.waitFor(() => expect(argus.analysis.id).toBe("run-1"));
    expect(argus.incident?.id).toBe("second");
    expect(argus.analysis.status).toBe("running");
  });

  it("drops late events from an earlier run", async () => {
    const listeners: ((event: StreamEvent) => void)[] = [];
    const stream: Api["stream"] = (_id, onEvent) => {
      listeners.push(onEvent);
      return vi.fn();
    };
    show({ ...fixtureApi, stream });
    await screen.findByText(/What is real/);
    await act(() => argus.runAnalysis(null, true));
    await act(() => argus.runAnalysis(null, true));
    act(() => listeners[0]!({ type: "done", status: "done" }));
    expect(argus.analysis.status).toBe("running");
    act(() => listeners[1]!({ type: "done", status: "done" }));
    expect(argus.analysis.status).toBe("done");
  });
});
