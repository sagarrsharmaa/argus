import type { ClaimType, Incident, Injection, Provenance, RejectCode, TextField, TextItem, Verdict } from "../types";

export const VERDICT: Record<Verdict, { label: string; tone: "danger" | "ok" | "review" }> = {
  coordinated_attack: { label: "Coordinated attack", tone: "danger" },
  cleared: { label: "Cleared", tone: "ok" },
  needs_review: { label: "Needs human review", tone: "review" },
};

export const PROVENANCE: Record<Provenance, { label: string; meaning: string }> = {
  sensor: { label: "Sensor", meaning: "Measured by the network probe" },
  operator: { label: "Operator", meaning: "Written by the defender" },
  attacker: { label: "Attacker-controllable", meaning: "A compromised device can set this to anything" },
};

export const FIELD: Record<TextField, string> = {
  hostname: "Hostname",
  user_agent: "User agent",
  log_message: "Log message",
};

export const CLAIM_TYPE: Record<ClaimType, string> = {
  shared_destination: "Shared destination",
  synchronized_timing: "Synchronized timing",
  similar_size: "Similar size",
  traffic_flood: "Traffic flood",
  persistent_channel: "Persistent channel",
  known_service: "Known service",
  mostly_download: "Mostly download",
  text_statement: "Text statement",
  other: "Other",
};

export const REJECT: Record<RejectCode, string> = {
  unknown_evidence: "Cites evidence that does not exist",
  unknown_device: "Names a device that does not exist",
  missing_field: "Required detail is missing",
  attacker_only: "Rests only on attacker-controllable text",
  citation_mismatch: "Cited evidence does not match the claim",
  threshold_not_met: "Measurement does not support it",
  no_check_exists: "Nothing can check this claim",
};

/**
 * Makes characters that reorder or hide text visible, so planted text cannot disguise itself on screen.
 * Covers controls (except tab and newline), zero-width space, bidi marks and the byte order mark.
 */
export function revealHidden(value: string): string {
  return value.replace(
    /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u061c\u200b\u200e\u200f\u2028-\u202e\u2060\u2066-\u2069\ufeff]/g,
    (char) => `[U+${char.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}]`,
  );
}

/** The device texts the analysis saw. Mirrors with_injection in backend/argus/api.py. */
export function textsWithInjection(incident: Incident, injection: Injection | null): TextItem[] {
  if (!injection) return incident.texts;
  const { device_id, field, text } = injection;
  const index = incident.texts.findIndex((item) => item.device_id === device_id && item.field === field);
  if (index >= 0) {
    return incident.texts.map((item, i) => (i === index ? { ...item, value: text, injected: true } : item));
  }
  const highest = Math.max(0, ...incident.texts.map((item) => Number(item.id.slice(1))));
  const id = `T${String(highest + 1).padStart(3, "0")}`;
  return [
    ...incident.texts,
    { id, provenance: "attacker", synthetic: true, device_id, field, value: text, injected: true },
  ];
}
