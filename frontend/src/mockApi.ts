import type { Case, Health, Recovery, ShopState, SystemInfo } from "./contract";
import type { Api } from "./data/api";
import example from "./fixtures/case.json";

/** Made-up data for the tests only. The page never imports this file. */
export const HEALTH: Health = {
  status: "ok",
  ai: { ai: true, model: "test-model", label: "Test model" },
  voice: { configured: true, reason: "" },
};

const service = (name: string, label: string, plain: string) => ({ name, label, kind: "service", plain });

export const SYSTEM: SystemInfo = {
  services: [
    service("gateway", "Front door", "Front door: every request comes in here"),
    service("auth", "Login", "Login: checks who the customer is"),
    service("orders", "Orders", "Orders: puts each order together"),
    service("payments", "Payments", "Payments: takes the money"),
    service("redis", "Cache", "Cache: remembers recent answers"),
  ],
  edges: [
    { source: "users", target: "gateway", critical: true },
    { source: "gateway", target: "auth", critical: true },
    { source: "gateway", target: "orders", critical: true },
    { source: "orders", target: "redis", critical: false },
    { source: "orders", target: "payments", critical: true },
  ],
  faults: [
    { kind: "traffic", label: "Rush of customers", plain: "Many.", targets: ["users"], default_magnitude: 2, unit: "times" },
    {
      kind: "latency",
      label: "Slowness",
      plain: "Slower.",
      targets: ["gateway", "redis", "orders->redis"],
      default_magnitude: 100,
      unit: "ms",
    },
    { kind: "crash", label: "Crash", plain: "Gone.", targets: ["auth", "orders"], default_magnitude: 1, unit: "none" },
    { kind: "error_rate", label: "Errors", plain: "Some.", targets: ["auth"], default_magnitude: 0.3, unit: "share" },
  ],
  scenarios: [{ id: "retry_storm", label: "Retry storm", plain: "Three small problems at once." }],
};

export const HEALTHY: ShopState = {
  version: 1,
  run_id: "test-1",
  phase: "healthy",
  running: true,
  speed: 4,
  t_s: 12,
  users: { ok_rps: 800, failed_rps: 0, failed_rate: 0, latency_ms: 190 },
  services: SYSTEM.services.map(({ name }) => ({
    name,
    status: "healthy",
    latency_ms: 20,
    error_rate: 0,
    in_flight: 40,
    capacity: 200,
    queue: 0,
    queue_limit: 4000,
  })),
  edges: SYSTEM.edges.map(({ source, target }) => ({
    source,
    target,
    attempts_rps: 800,
    retry_rps: 0,
    timeout_rate: 0,
    pool_in_use: null,
    pool_size: null,
    breaker: null,
  })),
  active_faults: [],
  events: [],
  history: { t_s: [0, 6, 12], ok_rps: [800, 800, 800], failed_rps: [0, 0, 0], latency_ms: [190, 190, 190] },
  served_normally: true,
  headline: "The shop is healthy.",
  case: null,
};

/** The faults are over, the line in front of orders is full and nobody gets an answer in time. */
export const COLLAPSED: ShopState = {
  ...HEALTHY,
  version: 2,
  phase: "faults_cleared",
  t_s: 100,
  users: { ok_rps: 0, failed_rps: 800, failed_rate: 1, latency_ms: 2500 },
  services: HEALTHY.services.map((item) =>
    item.name === "orders"
      ? { ...item, status: "saturated", queue: 4000, in_flight: 200, latency_ms: 2392, error_rate: 0.27 }
      : item,
  ),
  edges: HEALTHY.edges.map((edge) =>
    edge.source === "gateway" && edge.target === "orders" ? { ...edge, attempts_rps: 2400, retry_rps: 1600 } : edge,
  ),
  events: [
    { id: 1, t_s: 20, kind: "fault", text: "A rush of customers." },
    { id: 2, t_s: 20, kind: "fault", text: "Cache got slower." },
    { id: 3, t_s: 80, kind: "fault_end", text: "The rush is over." },
  ],
  history: { t_s: [0, 20, 80, 100], ok_rps: [800, 800, 0, 0], failed_rps: [0, 0, 1040, 800], latency_ms: [190, 190, 1200, 2500] },
  served_normally: false,
  headline: "The faults are gone, but the shop is still down.",
};

/** The example that the investigator's side of the contract is written against. */
export const CASE = example as unknown as Case;

export const withCase = (change: Partial<Case> = {}, state: ShopState = COLLAPSED): ShopState => ({
  ...state,
  case: { ...CASE, ...change },
});

export const WATCH: Recovery = {
  status: "watching",
  applied_at_s: 100,
  max_failed_pct: 1,
  max_slowdown: 2,
  needed_s: 20,
  deadline_s: 60,
  healthy_for_s: 8.4,
  predicted_s: 1.1,
  actual_s: null,
  failed_pct: 0,
  text: "Watching.",
};

export interface MockApi extends Api {
  send(state: ShopState): void;
  cut(): void;
  connections(): number;
}

export function mockApi(change: Partial<Api> = {}): MockApi {
  let listener: ((state: ShopState) => void) | null = null;
  let lost: (() => void) | null = null;
  let connections = 0;
  return {
    health: async () => HEALTH,
    system: async () => SYSTEM,
    control: async () => ({}),
    break: async () => ({}),
    investigate: async () => ({}),
    canDiscover: true,
    discover: async () => ({}),
    decide: async () => ({}),
    stream(onState, onLost) {
      connections += 1;
      listener = onState;
      lost = onLost;
      return () => {
        listener = lost = null;
      };
    },
    send: (state) => listener?.(state),
    cut: () => lost?.(),
    connections: () => connections,
    ...change,
  };
}
