import { afterEach, describe, expect, it, vi } from "vitest";
import raw from "../fixtures/incident.json";
import { layoutGraph } from "../graph/layout";
import { buildLanes } from "../timeline/Timeline";
import type { Incident, StreamEvent } from "../types";
import { analysisReducer, idleAnalysis } from "./analysis";
import { httpApi } from "./api";
import { expandHighlight } from "./lit";

const incident = raw.incident as unknown as Incident;
const stream = raw.stream as unknown as StreamEvent[];
const play = (events: StreamEvent[], from = idleAnalysis) =>
  events.reduce((state, event) => analysisReducer(state, { type: "stream", event }), from);

describe("analysis reducer", () => {
  it("ends with both results and a pending proposal", () => {
    const state = play(stream);
    expect(state.status).toBe("done");
    expect(state.argus.claims.map((c) => c.status)).toEqual(["verified", "verified", "rejected", "untrusted"]);
    expect(state.naive.result?.verdict).toBe("cleared");
    expect(state.containment?.status).toBe("pending");
  });

  it("does not duplicate claims or tools when the stream is replayed", () => {
    const partial = stream.filter((event) => event.type !== "arm_finished" && event.type !== "done");
    expect(play(partial, play(partial))).toEqual(play(partial));
  });

  it("keeps the ARGUS result when the naive arm fails", () => {
    const state = play([...stream.slice(0, -1), { type: "arm_failed", mode: "naive", message: "late" }]);
    expect(state.naive).toMatchObject({ status: "failed", error: "late" });
    expect(state.argus.status).toBe("done");
  });
});

describe("http api", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports the server's own error message", async () => {
    const body = JSON.stringify({ error: { code: "busy", message: "Another analysis is running." } });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body, { status: 409 })));
    await expect(httpApi.health()).rejects.toMatchObject({ code: "busy", message: "Another analysis is running." });
  });

  it("explains a proxy error page and a dead server", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>", { status: 502 })));
    await expect(httpApi.health()).rejects.toMatchObject({ code: "http_error", status: 502 });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("x")));
    await expect(httpApi.health()).rejects.toMatchObject({ code: "unreachable" });
  });
});

describe("graph layout", () => {
  it("places every node inside the canvas in both views", () => {
    for (const view of ["device", "group"] as const) {
      const { places } = layoutGraph(incident, view, 700, 400);
      expect(places.size).toBe(incident.nodes.length);
      for (const { x, y } of places.values()) {
        expect(x).toBeGreaterThanOrEqual(0);
        expect(x).toBeLessThanOrEqual(700);
        expect(y).toBeGreaterThanOrEqual(0);
        expect(y).toBeLessThanOrEqual(400);
      }
    }
  });

  it("orders the per-device view by baseline rank, not by group", () => {
    const { places } = layoutGraph(incident, "device", 700, 400);
    const order = incident.nodes
      .filter((node) => node.role === "device")
      .sort((a, b) => {
        const [p, q] = [places.get(a.id)!, places.get(b.id)!];
        return p.y - q.y || p.x - q.x;
      })
      .map((node) => node.baseline?.rank);
    expect(order).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  });
});

describe("timeline", () => {
  it("clips events to the window and marks early starts", () => {
    const early = {
      ...incident,
      events: [{ ...incident.events[0]!, first_seen: "1999-12-31T00:00:00", last_seen: "2001-01-01T00:00:00" }],
    };
    expect(buildLanes(early)[0]!.bars[0]).toMatchObject({ left: 0, width: 100, startsBefore: true });
  });
});

describe("highlight", () => {
  it("expands a claim to its devices and evidence, and an event to its ends", () => {
    const claims = play(stream).argus.claims.map((c) => c.claim);
    expect([...expandHighlight(new Set(["C2"]), claims, incident.events)].sort()).toEqual(
      ["10.0.0.11", "10.0.0.12", "203.0.113.50", "C2", "E004", "E005"].sort(),
    );
    expect(expandHighlight(new Set(["E001"]), [], incident.events)).toEqual(
      new Set(["E001", "10.0.0.11", "203.0.113.7"]),
    );
  });
});
