import { afterEach, describe, expect, it, vi } from "vitest";
import { request } from "./data/api";
import { arrivingOf, ordersOfTen, percent, problemName, seconds, strength } from "./format";
import { faultMarks, placeLabels, roundTop } from "./history/History";
import { placesTaken } from "./map/SystemMap";
import { bands, tallLayout, wideLayout, type Layout } from "./map/layout";
import { COLLAPSED, SYSTEM } from "./mockApi";
import { focusServices, microphoneMessage } from "./panels/voiceSession";
import { placesOf } from "./picture/Marks";

afterEach(() => vi.unstubAllGlobals());

describe("request", () => {
  const answer = (body: string, status: number) => vi.stubGlobal("fetch", async () => new Response(body, { status }));

  it("reads the server's own message, and has one for everything else", async () => {
    answer('{"error":{"code":"faults_active","message":"Already."}}', 409);
    await expect(request("/api/break", {})).rejects.toMatchObject({ code: "faults_active", message: "Already.", status: 409 });
    answer("Bad gateway", 502);
    await expect(request("/api/state")).rejects.toMatchObject({ code: "http_error", status: 502 });
    answer("<html>", 200);
    await expect(request("/api/state")).rejects.toMatchObject({ code: "bad_reply" });
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError()));
    await expect(request("/api/state")).rejects.toMatchObject({ code: "unreachable", status: 0 });
  });
});

describe("orders of ten", () => {
  const of = (failed_rate: number) =>
    ordersOfTen({ ok_rps: 1000 * (1 - failed_rate), failed_rps: 1000 * failed_rate });

  it("counts, and never hides a few failures or successes", () => {
    expect(of(0)).toEqual({ through: 10, share: "10 of 10" });
    expect(of(0.02)?.share).toBe("Almost all");
    expect(of(0.84)?.through).toBe(2);
    expect(of(0.98)?.share).toBe("Almost no");
    expect(of(1)?.share).toBe("0 of 10");
    expect(ordersOfTen({ ok_rps: 0, failed_rps: 0 })).toBeNull();
  });
});

describe("the waiting line as marks", () => {
  it("keeps one scale, so that a shorter line looks shorter", () => {
    expect(placesOf({ queue: 4000, queue_limit: 4000 })).toEqual({ unit: 100, places: 40, taken: 40 });
    expect(placesOf({ queue: 400, queue_limit: 400 })).toEqual({ unit: 100, places: 4, taken: 4 });
    expect(placesOf({ queue: 8000, queue_limit: 8000 })).toEqual({ unit: 200, places: 40, taken: 40 });
  });

  it("shows even one that waits, and none when nobody does", () => {
    expect(placesOf({ queue: 1, queue_limit: 4000 }).taken).toBe(1);
    expect(placesOf({ queue: 0.4, queue_limit: 4000 }).taken).toBe(0);
  });
});

describe("map", () => {
  const overlap = ({ boxes, width, height }: Layout) => {
    const all = Object.values(boxes);
    for (const box of all) {
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      expect(box.y + box.height).toBeLessThanOrEqual(height);
    }
    return all.some((a, i) =>
      all.slice(i + 1).some((b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height),
    );
  };

  it("places every service inside the picture, and none on top of another", () => {
    for (const layout of [wideLayout(SYSTEM.services, SYSTEM.edges), tallLayout(SYSTEM.services, SYSTEM.edges)]) {
      expect(Object.keys(layout.boxes)).toHaveLength(SYSTEM.services.length + 1);
      expect(overlap(layout)).toBe(false);
    }
  });

  it("makes a line as thick as its traffic, with the retries apart", () => {
    const calm = bands("wide", 800, 0);
    const storm = bands("wide", 2400, 1600);
    expect(calm.retry).toBe(0);
    expect(storm.first).toBeCloseTo(calm.first);
    expect(storm.retry).toBeCloseTo(2 * calm.first);
    expect(bands("wide", 0, 0)).toEqual({ first: 0, retry: 0 });
    const huge = bands("wide", 100_000, 50_000);
    expect(huge.first + huge.retry).toBeLessThanOrEqual(41);
  });

  it("fills the last place only when the line is full", () => {
    expect([0, 1, 2000, 3900, 4000].map((queue) => placesTaken(queue, 4000))).toEqual([0, 1, 8, 15, 16]);
    expect(placesTaken(5, 0)).toBe(0);
  });
});

describe("history", () => {
  it("shows faults that start together as one mark", () => {
    expect(faultMarks(COLLAPSED.events)).toEqual([
      { t_s: 20, start: true, text: "We broke it" },
      { t_s: 80, start: false, text: "It ended" },
    ]);
  });

  it("keeps the words of close marks apart", () => {
    const xs = [0.19, 0.31, 0.35, 0.84];
    const spans = placeLabels(xs).map(({ left, row }, i) => ({ row, from: left ? xs[i]! - 0.24 : xs[i]! }));
    spans.forEach((a, i) => {
      for (const b of spans.slice(i + 1)) expect(a.row !== b.row || Math.abs(a.from - b.from) >= 0.24).toBe(true);
    });
    expect(placeLabels([0.1, 0.9])).toEqual([
      { left: false, row: 0 },
      { left: true, row: 0 },
    ]);
  });

  it("rounds the top up", () => {
    expect([0, 800, 1040, 2400].map(roundTop)).toEqual([1, 800, 1500, 2500]);
  });
});

describe("words", () => {
  it("names the same small share as the server does, and never hides it", () => {
    expect([0, 0.2, 0.94, 14.4, 99.7, 100].map(percent)).toEqual(["0%", "under 1%", "1%", "14%", "over 99%", "100%"]);
  });

  it("says what goes wrong, and what a cache is", () => {
    const services = SYSTEM.services.map((item) => (item.name === "redis" ? { ...item, kind: "cache" } : item));
    services.push({ name: "postgres", label: "Database", kind: "database", plain: "Database: keeps the records" });
    const system = { ...SYSTEM, services };
    expect(problemName(system, { kind: "latency", target: "orders->redis" })).toBe("Slow cache (quick memory)");
    expect(problemName(system, { kind: "packet_loss", target: "orders->redis" })).toBe("Lost messages to the cache");
    expect(problemName(system, { kind: "packet_loss", target: "postgres" })).toBe("Lost messages to the database");
    expect(problemName(system, { kind: "latency", target: "postgres" })).toBe("Slow database");
    expect(problemName(system, { kind: "packet_loss", target: "payments" })).toBe("Lost messages to Payments");
    expect(problemName(system, { kind: "crash", target: "payments" })).toBe("Payments crashed");
    expect(problemName(system, { kind: "something_new", target: "auth" })).toBeNull();
  });

  it("counts the orders that arrive, not those that end", () => {
    // A line that clears: many more end than arrive.
    const users = { ...COLLAPSED.users, ok_rps: 1500, failed_rps: 513 };
    expect(arrivingOf({ ...COLLAPSED, users })).toBe(800);
    expect(arrivingOf({ ...COLLAPSED, edges: [] })).toBeNull();
  });

  it("counts one second as one", () => {
    expect([0.96, 1, 1.1, 12.4].map(seconds)).toEqual(["1 second", "1 second", "1.1 seconds", "12 seconds"]);
  });

  it("writes strengths for people", () => {
    expect([strength(0.05, "share"), strength(100, "ms"), strength(2, "times"), strength(1, "none")]).toEqual([
      "5%",
      "100 ms",
      "2 times",
      "",
    ]);
  });
});

describe("voice", () => {
  it("accepts only the focus command", () => {
    expect(focusServices({ command: "focus", payload: { services: ["orders", 7] } })).toEqual(["orders"]);
    expect(focusServices({ command: "break", payload: { services: ["orders"] } })).toBeNull();
    expect(focusServices({ command: "focus" })).toBeNull();
  });

  it("says what to do for each microphone problem", () => {
    const messages = ["permissions", "not-found", "in-use", "unknown"].map(microphoneMessage);
    expect(new Set(messages).size).toBe(4);
  });
});
