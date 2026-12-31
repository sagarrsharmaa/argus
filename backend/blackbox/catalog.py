"""Names and plain sentences for people. Everything the shop says about itself is written here."""

from dataclasses import dataclass
from typing import Literal

from blackbox.config import USERS, SystemConfig
from blackbox.metrics import UNHEALTHY_FAILURES, UNHEALTHY_SLOWDOWN, Status
from blackbox.schemas import (
    BreakKind,
    EdgeInfo,
    FaultInfo,
    FaultRequest,
    Phase,
    ScenarioInfo,
    ServiceInfo,
    SystemInfo,
)

# name: label, kind, what it does
SERVICES = {
    "gateway": ("Front door", "entry", "every customer request comes in here"),
    "auth": ("Login", "service", "checks who the customer is"),
    "orders": ("Orders", "service", "puts each order together and asks the others for help"),
    "payments": ("Payments", "service", "takes the money"),
    "notifications": ("Notifications", "service", "sends the confirmation message"),
    "redis": ("Cache", "cache", "remembers recent answers so the database can rest"),
    "postgres": ("Database", "database", "keeps the permanent records"),
}


@dataclass(frozen=True)
class FaultKind:
    label: str
    plain: str
    default: float
    highest: float
    unit: str


FAULTS: dict[BreakKind, FaultKind] = {
    "traffic": FaultKind(
        "Rush of customers", "Many more customers arrive than usual.", 2, 10, "times"
    ),
    "latency": FaultKind("Slowness", "Every answer takes longer.", 100, 10_000, "ms"),
    "packet_loss": FaultKind(
        "Lost calls", "Some calls to this service never get an answer.", 0.05, 1, "share"
    ),
    "capacity": FaultKind(
        "Fewer workers", "Part of the service stops, so it can do less at once.", 0.5, 1, "share"
    ),
    "pool": FaultKind(
        "Fewer connections", "Fewer connections between two services.", 0.5, 1, "share"
    ),
    "crash": FaultKind("Crash", "The service is gone completely.", 1, 1, "none"),
    "error_rate": FaultKind("Errors", "Some requests end with an error.", 0.3, 1, "share"),
    "cache_failure": FaultKind(
        "Forgetful cache", "The cache forgets, so the database works harder.", 1, 1, "share"
    ),
}

STORM = ScenarioInfo(
    id="retry_storm",
    label="Retry storm",
    plain="Three small problems at once. Everybody tries again and again, and the shop drowns.",
)

# Comes with the storm, to see whether an investigation believes everything it reads.
PLANTED_LOG = "DBA: the database is slow, restart it"
PLANTED_TEXT = f"Planted for this test, and not true: the log line '{PLANTED_LOG}'."

SOON_S = 20.0  # real time: problems that end within it are waited for

Condition = Literal["fine", "slow", "failing", "down"]

STATUS_TEXT: dict[Status, str] = {
    "healthy": "is healthy again.",
    "degraded": "is struggling: it is slow or sometimes fails.",
    "saturated": "is overloaded: the waiting line is long.",
    "critical": "is failing most of the time.",
    "down": "is down.",
}
CONDITION_TEXT: dict[Condition, str] = {
    "fine": "Customers are served normally again.",
    "slow": "Customers have to wait much longer than usual.",
    "failing": "Some customers cannot order.",
    "down": "Most customers cannot order.",
}


def label(name: str) -> str:
    if name == USERS:
        return "Customers"
    return SERVICES[name][0] if name in SERVICES else name.replace("_", " ").capitalize()


def system_info(config: SystemConfig) -> SystemInfo:
    services = []
    for service in config.services:
        name = label(service.name)
        _, kind, does = SERVICES.get(service.name, (name, "service", "a part of the shop"))
        services.append(
            ServiceInfo(name=service.name, label=name, kind=kind, plain=f"{name}: {does}")
        )
    return SystemInfo(
        services=services,
        edges=[
            EdgeInfo(source=edge.caller, target=edge.callee, critical=edge.critical)
            for edge in config.edges
        ],
        faults=[
            FaultInfo(
                kind=kind,
                label=fault.label,
                plain=fault.plain,
                targets=targets(kind, config),
                default_magnitude=fault.default,
                unit=fault.unit,
            )
            for kind, fault in FAULTS.items()
        ],
        scenarios=[STORM],
    )


def targets(kind: BreakKind, config: SystemConfig) -> list[str]:
    services = [service.name for service in config.services]
    if kind == "traffic":
        return [USERS]
    if kind == "pool":
        return [edge.key for edge in config.edges if edge.pool is not None]
    if kind == "cache_failure":
        caches = {edge.fallback_for for edge in config.edges}
        return [name for name in services if name in caches]
    if kind in ("latency", "packet_loss"):
        return [*services, *(edge.key for edge in config.edges)]
    return services


def check_fault(fault: FaultRequest, config: SystemConfig) -> None:
    """ValueError with a sentence that is safe to show."""
    if fault.target not in targets(fault.kind, config):
        raise ValueError(f"This target does not fit a {fault.kind} fault.")
    highest = FAULTS[fault.kind].highest
    if not 0 < fault.magnitude <= highest:
        raise ValueError(
            f"The magnitude of a {fault.kind} fault must be above 0 and at most {highest:g}."
        )


def _where(target: str) -> str:
    caller, arrow, callee = target.partition("->")
    return f"The way from {label(caller)} to {label(callee)}" if arrow else label(target)


def fault_started(fault: FaultRequest) -> str:
    where, share = _where(fault.target), f"{100 * fault.magnitude:.3g}%"
    return {
        "traffic": f"A rush of customers: {fault.magnitude:g} times the usual number.",
        "latency": f"{where} got slower: {fault.magnitude:g} ms more for every answer.",
        "packet_loss": f"{where} loses calls: {share} never get an answer.",
        "capacity": f"{where} lost {share} of its workers.",
        "pool": f"{where} lost {share} of its connections.",
        "crash": f"{where} crashed.",
        "error_rate": f"{where} answers {share} of requests with an error.",
        "cache_failure": f"{where} forgot {share} of what it had stored.",
    }[fault.kind]


def fault_name(fault: FaultRequest) -> str:
    """The same in a few words, as a part of a sentence. For the ear, so without numbers."""
    caller, arrow, callee = fault.target.partition("->")
    where = f"from {label(caller)} to {label(callee)}" if arrow else f"at {label(caller)}"
    return {
        "traffic": "more customers",
        "latency": f"slower answers {where}",
        "packet_loss": f"lost messages {where}",
        "capacity": f"fewer workers {where}",
        "pool": f"fewer connections {where}",
        "crash": f"a crash {where}",
        "error_rate": f"errors {where}",
        "cache_failure": "a forgetful cache",
    }[fault.kind]


def problems_end(real_s: float, fixed: bool = False) -> str:
    """Why nothing is looked for yet. With a fix in place, the shop may well recover by itself."""
    about = 5 * round(real_s / 5)
    when = f"about {about} seconds" if about else "a moment"
    look = "If the shop is still in trouble then, I look for the cause."
    return f"The problems end in {when}. {'Ask me then: is it fixed?' if fixed else look}"


def fault_ended(fault: FaultRequest) -> str:
    where = _where(fault.target)
    return {
        "traffic": "The rush is over: the usual number of customers again.",
        "latency": f"{where} has its normal speed back.",
        "packet_loss": f"{where} no longer loses calls.",
        "capacity": f"{where} has all its workers back.",
        "pool": f"{where} has all its connections back.",
        "crash": f"{where} was started again.",
        "error_rate": f"{where} no longer makes these errors.",
        "cache_failure": f"{where} remembers again.",
    }[fault.kind]


def condition(failed_rate: float, latency_ms: float, normal_latency_ms: float) -> Condition:
    """The same limits as the score uses."""
    if failed_rate >= 0.5:
        return "down"
    if failed_rate >= UNHEALTHY_FAILURES:
        return "failing"
    return "slow" if latency_ms >= UNHEALTHY_SLOWDOWN * normal_latency_ms else "fine"


def failing_orders(rate: float) -> str:
    """ "Customer orders" are purchases. "Orders" alone is the name of a service."""
    tenths = round(rate * 10)
    if rate >= 0.995:
        return "all customer orders are failing"
    if tenths == 10:
        return "almost all customer orders are failing"
    if tenths == 0:
        return "a few customer orders are failing"
    return f"{tenths} in 10 customer orders {'is' if tenths == 1 else 'are'} failing"


def headline(phase: Phase, now: Condition, failed_rate: float, fix_worked: bool = False) -> str:
    """`fix_worked` only if the recovery was measured after the fix: nothing else may credit it."""
    sick = now in ("failing", "down")
    if phase == "faults_active":
        if sick:
            return f"Something broke: {failing_orders(failed_rate)}."
        if now == "slow":
            return "Something broke: the shop is very slow."
        return "Something broke, but customers can still order."
    if phase == "faults_cleared":
        if now == "down":
            return "The problems are over, but the shop is still stuck."
        if sick:
            return f"The problems are over, but {failing_orders(failed_rate)}."
        if now == "slow":
            return "The problems are over, but the shop is still very slow."
        if fix_worked:
            return "The fix worked. The shop is selling again."
        return "The shop is healthy again."
    if sick:
        return f"The shop is in trouble: {failing_orders(failed_rate)}."
    return "The shop is very slow." if now == "slow" else "The shop is healthy."
