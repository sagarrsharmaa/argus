"""The shop and the "Retry Storm" scenario. Data only: why each value is plausible is in
docs/BLACKBOX_SIMULATOR.md."""

from blackbox.config import Edge, Fault, Scenario, Service, SystemConfig

FAULT_START_S = 30.0
FAULT_END_S = 90.0
DURATION_S = 240.0


def shop() -> SystemConfig:
    return SystemConfig(
        rps=800,
        services=(
            Service(name="gateway", replicas=4, workers=1000, queue=1000, latency_ms=5),
            Service(name="auth", replicas=2, workers=50, queue=500, latency_ms=10),
            Service(name="orders", replicas=4, workers=50, queue=1000, latency_ms=20),
            Service(name="payments", replicas=4, workers=100, queue=500, latency_ms=60),
            Service(name="notifications", replicas=2, workers=50, queue=500, latency_ms=20),
            Service(name="redis", workers=1000, queue=1000, latency_ms=1, hit_ratio=0.9),
            Service(name="postgres", workers=32, queue=1000, latency_ms=8),
        ),
        edges=(
            Edge(caller="users", callee="gateway", timeout_ms=10000, network_ms=20),
            Edge(caller="gateway", callee="auth", timeout_ms=500, attempts=2, backoff_ms=50),
            Edge(caller="gateway", callee="orders", timeout_ms=1000, attempts=3, backoff_ms=100),
            Edge(
                caller="orders",
                callee="redis",
                timeout_ms=50,
                critical=False,
            ),
            Edge(
                caller="orders",
                callee="postgres",
                timeout_ms=1000,
                attempts=2,
                backoff_ms=50,
                pool=20,
                fallback_for="redis",
            ),
            Edge(caller="orders", callee="payments", timeout_ms=1000, attempts=3, backoff_ms=100),
            Edge(caller="payments", callee="notifications", timeout_ms=500, critical=False),
        ),
    )


TRAFFIC = Fault(
    kind="traffic", target="users", magnitude=1.3, start_s=FAULT_START_S, end_s=FAULT_END_S
)
REDIS_LATENCY = Fault(
    kind="latency", target="redis", magnitude=100, start_s=FAULT_START_S, end_s=FAULT_END_S
)
PAYMENT_LOSS = Fault(
    kind="packet_loss",
    target="payments",
    magnitude=0.05,
    start_s=FAULT_START_S,
    end_s=FAULT_END_S,
)


def retry_storm(faults: tuple[Fault, ...] = (TRAFFIC, REDIS_LATENCY, PAYMENT_LOSS)) -> Scenario:
    return Scenario(config=shop(), faults=faults, duration_s=DURATION_S)
