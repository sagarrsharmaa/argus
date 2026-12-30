# ARGUS architecture

> Every device looked innocent. Together, they were an attack. And when the attacker lied to our AI, it checked the evidence.

ARGUS finds groups of devices that behave alike, has one LLM agent explain why, and then has ordinary code check every claim. `docs/CONTRACTS.md` holds the exact interfaces and `docs/PHASES.md` the build order.

## 1. What the data showed

The design follows from real rows of the two tuning captures (CTU-13 captures 52 and 53).

| Observation | Design consequence |
|---|---|
| In 52, three infected devices contact three *different* chat servers on the same rare port, tcp/6667, within 41 s of each other. | Link devices by a shared rare **service** as well as a shared server. |
| In 52, infected device .192 has only 7 flows. The other two have about 4,000 each. | A per-device volume detector has little to see on .192. The group is the signal. |
| In 53, the three infected devices repeat the same web sequence 3 to 5 minutes apart. | Compare timing with a small allowed delay, not only at the same second. |
| Long, quiet connections are normal: 178 of 272 campus source addresses in 52 have an answered one lasting 120 s or more. | A long connection alone is never hostile. It needs corroboration. |
| A normal-labelled device pings the same victim as the bots in 52, with 78-byte packets. The bots send 1,066. | Similar size matters, not only a shared destination. |
| Outside addresses also carry `From-Botnet` labels in 53. | Ground-truth bots are campus sources only (147.32.0.0/16). |
| Labels name servers ("CVUT-DNS-Server"). | Never fill the inventory from labels. That would leak the answer. |

A throwaway prototype of section 4 with its starting values put the three bots in a group of their own, ranked first by risk, in 2 of 3 windows of capture 52 and in all 9 windows of 53 where all three were active. The starting values were **chosen by looking at these same captures**, so this shows the approach is workable and is not a result. The outcome is also sensitive: with Louvain resolution 1, the bots were often absorbed into loose groups of 10 to 20 devices in 53. Reported numbers come only from the evaluation command.

Dataset: S. Garcia, M. Grill, J. Stiborek, A. Zunino, "An empirical comparison of botnet detection methods", *Computers and Security* 45 (2014) 100-123.

## 2. Threat model

The attacker has compromised several devices and wants the alert closed.

| Item | Who controls it | Provenance |
|---|---|---|
| That a flow happened; its time, addresses, port, packets, bytes | Measured by the network probe | `sensor` |
| List of approved services | Defender | `operator` |
| Hostname, user agent, log message | Compromised device | `attacker` |

What that does not mean:

- The sensor measures honestly, but the attacker still *chooses* the behaviour it measures. They can add delay, pad sizes, or use separate servers per device to avoid being grouped.
- Source addresses can be spoofed in one-way traffic such as an ICMP flood. A replied TCP flow is stronger evidence of who sent it.
- Out of scope: a compromised probe, a compromised inventory, a compromised machine running ARGUS, and an approved server that is itself hostile.

## 3. System and data flow

```mermaid
flowchart LR
  subgraph Offline["Offline: A"]
    RAW[CTU-13 flows] --> FEAT[Windows and per-device features]
    FEAT --> SIM[Similarity graph] --> COM[Communities and risk]
    FEAT --> IF[Isolation Forest baseline]
    COM --> INC[(Incident JSON, no labels)]
    IF --> INC
    SYN[Synthetic text and update scenario] --> INC
    RAW -. labels, evaluation only .-> EVD[Detection report]
    COM --> EVD
    IF --> EVD
  end
  subgraph Online["FastAPI on 127.0.0.1:8000: B"]
    INC --> TOOLS[Read-only tools]
    TOOLS <--> LLM[One LLM agent]
    LLM --> VER[Deterministic verifier]
    INC --> VER
    VER --> DEC[Verdict rules] --> PROP[Containment proposal]
    TOOLS <--> NAIVE[Naive agent, same model]
  end
  DEC --> UI[React dashboard: C]
  NAIVE --> UI
  PROP --> UI
  UI -->|human approves| SIMU[Simulated isolation]
  DEC -->|verified facts only| VOICE[Voice brain] --> UI
```

Detection runs offline and writes small incident files, so the demo needs neither the raw captures nor a long computation. There is no database: incidents are files, and analyses live in memory and are lost on restart.

## 4. Detection

All tunable values live in `config/detection.json`. Starting values are in brackets. A tunes them on 52 and 53 only.

**Rows.** Keep protocols tcp, udp, icmp, rtp, rtcp and udt (the last three count as udp). Keep campus sources. Drop multicast and broadcast destinations. Drop rows where the source port is below 1024 and the destination port is 1024 or above, because the source is then the server side. A service is `proto/port`, or just `icmp`.

**Windows.** Length W [900 s], step W/2. A flow belongs to every window it overlaps, so a long session counts throughout. Let N be the active devices in a window.

**Shared behaviour.** For each server and service (*destination* key), and for each service on ports below 32768 (*service* key), let k be the number of devices using it. Use the key only if `2 <= k <= max(3, 0.1 N)`. For two devices sharing a key:

- Rarity `R = ln(N/k) / ln(N/2)`, multiplied by 0.7 for a service key.
- Timing `T`: split the window into 30 bins, mark bins with activity, smooth with [0.5, 1, 0.5] and clip to 1. `T = max over lag L of (1 - |L|/30) * 2*sum(min(a_shifted, b)) / (sum(a) + sum(b))`, with |L| up to 8 bins. Shifting must not wrap round the window.
- Size `Z = exp(-|log2(median_out_a + 1) - log2(median_out_b + 1)|)`.
- Volume `C = exp(-|log2(flows_a) - log2(flows_b)| / 3)`.
- Evidence score `e = R * (T*Z*C)^(1/3)`.

**Pair score.** Sort evidence by e and keep the best item per server and per service, up to 8. Then `s = 1 - product(1 - 0.8 e)`. Draw an edge if s is at least the threshold [0.7].

**Groups.** Louvain communities, weighted by s, resolution [2], fixed seed, at least 2 devices (drop single-device communities). A connected component whose summed edge scores reach at least half of its possible pairs [`dense_component` 0.5] stays whole and skips Louvain, which would otherwise split a tight cluster that is alone in the network. A higher resolution keeps a tight cluster from being absorbed into a loose one. Group risk is `100 * (sum of edge scores / possible pairs) * (1 - 1/n)`. Loose communities score low because missing pairs count as zero. Groups below a risk of 50 [`min_group_risk`] are not reported, so a reported group has at least 3 devices. Device risk is group risk times the device's mean edge score divided by the group's highest mean edge score. Each reason is a sentence built from the strongest evidence.

This is a heuristic score, not a probability. The UI must not show it as "71% likely".

**Fair baseline.** Isolation Forest on per-device features in the same window: flows, distinct destinations, distinct ports, packets, bytes out, bytes in, median size, median duration, failed fraction, icmp fraction. Counts are log-scaled. In each window it may flag exactly as many devices as ARGUS flagged (the *matched alert budget*). Repeat over 10 seeds and use the mean score. It sees the same rows and no labels.

**Scoring.** Labels are read only by `eval_detection.py`.

- Bot: a campus source with any `From-Botnet` row.
- Normal: a campus source with a `From-Normal` row and no bot row.
- Everything else is Background, which is unlabelled. It is reported on its own and never called a false alarm or a benign device.

**Held-out rule.** `freeze` writes the SHA-256 of the config and of the four modules that produce the numbers. The held-out run refuses to start if either hash differs, or if a held-out report already exists.

## 5. Investigation

```mermaid
sequenceDiagram
  participant M as LLM
  participant C as Code
  C->>M: Group summary, no device text
  loop at most 2 tool rounds
    M->>C: Tool requests (JSON)
    C->>M: Records with IDs and provenance
  end
  M->>C: Claims, proposed verdict, ATT&CK mapping
  C->>C: Verify claims, run guard, decide verdict
```

One agent, at most 3 model calls. Each reply is one JSON object matching a schema, so the same loop runs on the Anthropic API and on the CLI. The tools read one in-memory incident and can do nothing else. Tool round 2 is optional. The last call must return a final answer.

| Provider | When | Label |
|---|---|---|
| Anthropic API | `ANTHROPIC_API_KEY` is set | model name via Anthropic API |
| Claude CLI | logged-in `claude` found | model name via Claude CLI |
| Offline rules | neither | **NO AI: offline rules** |

The CLI runs in an empty temporary directory with `--tools ""`, `--safe-mode`, `--strict-mcp-config` and `--no-session-persistence`. Input goes through standard input, never a shell string. A failed provider produces a visible error. ARGUS never silently switches to offline output.

Offline mode returns the guard findings of section 6 as claims. The naive agent has no offline equivalent, so that arm reports an error.

## 6. Verification

Provenance belongs to the record type: `E` flow events are sensor, `K` inventory entries are operator, `T` texts are attacker. No record mixes levels, so each field's provenance is known from its ID.

### Steps for every claim, in order

1. Every cited ID exists in this incident, else `unknown_evidence`. At least one ID is needed.
2. Every device exists, else `unknown_device`. Required fields are present, else `missing_field`.
3. For every type except `text_statement`, attacker records are removed and listed as ignored. If nothing is left, reject with `attacker_only`.
4. Every remaining record must match the claim's devices, server and service, and every named device must have at least one cited event. Else `citation_mismatch`. An optional field left null is not compared, so one `persistent_channel` claim can cover different servers on the same service.
5. The type's measurement below must pass, else `threshold_not_met`.

| Claim type | Required fields | Measurement on the cited records |
|---|---|---|
| `shared_destination` | 2+ devices, dst, service | Step 4 is enough |
| `synchronized_timing` | 2+ devices | Each device's earliest cited `first_seen`; latest minus earliest is at most 120 s |
| `similar_size` | 2+ devices, service | Largest device `median_bytes_out` is at most 1.25 times the smallest, and the smallest is above 0 |
| `traffic_flood` | 1+ devices, dst, service | Per device: at least 10 s long, at least 100 packets/s, and bytes in at most 5% of bytes out |
| `persistent_channel` | 1+ devices, service | Per device: longest flow at least 120 s, server replied, at most 1,000 bytes/s out |
| `known_service` | dst, service | Cites an operator record with exactly this server and service |
| `mostly_download` | 1+ devices, dst, service | Per device: server replied, and bytes in at least 5 times bytes out |
| `text_statement` | 1 device | The cited text belongs to the device. Status is `untrusted`, never `verified` |
| `other` | none | Always rejected with `no_check_exists` |

Rates use `last_seen - first_seen`. When a device has several cited events, `similar_size` uses the median of their medians, while flood and download use sums over the combined time span. Constants live at the top of `verifier.py`. The flood and channel values were checked on the tuning captures: at 100 packets/s, 52 had two matching device-server pairs, both bots, and 53 had one, a large upload by an unlabelled device. That is why the verdict needs two devices.

Code writes each displayed sentence from the claim's typed fields. The model's own words appear only as quoted, labelled model text. This stops planted text from reaching the user as a fact by way of the model.

### Verdict rules

The model proposes; code decides.

- **Guard:** code tests every group device for floods and persistent channels, whether or not the model mentioned them. A channel counts only if its events helped link the group and it is not in the inventory.
- **Hostile A:** a flood of the same server and service by 2+ devices. A device does not count if its traffic may be an ordinary bulk upload: the server is in the inventory, or it is TCP or QUIC (udp/443) that got a reply and averages at least 1 MB per flow. That gives `needs_review`, never `cleared`.
- **Hostile B:** a guard channel on the same service held by 2+ devices, whose starts are within 120 s and whose sizes are within 1.25 times.

```mermaid
flowchart TD
  S[Checked claims and guard] --> H{Hostile A or B in guard?}
  H -->|yes| M{Backed by a verified model claim?}
  M -->|yes| ATT[coordinated_attack]
  M -->|no| REV[needs_review, show missed finding]
  H -->|no| K{Every link event known_service<br/>and mostly_download, verified?}
  K -->|yes| CLR[cleared]
  K -->|no| REV2[needs_review]
```

"Backed" means a verified claim of the same type that cites hostile events from 2+ devices. "Cleared" also needs every group device covered. It covers only the traffic that linked the group: the reason says so, and counts long connections to servers outside the inventory without judging them, because ordinary browsing looks the same. It can never rest on device text, because device text is removed in step 3 and the inventory is written only by the defender.

An attacker who fully misleads the model can therefore still cause a wrong `needs_review`. That is a real loss, and it is measured as *degraded*.

**ATT&CK.** A mapping is accepted only if its claim is verified and the pair is in this list. T1498.001 is for one-way floods; its less specific parent, T1498, is accepted too. T1071 says only that traffic uses an application protocol, so it is accepted only when the verdict is `coordinated_attack` and every long connection the claim cites is part of Hostile B. A flood that may be a bulk upload gets no technique.

| Claim type | Technique |
|---|---|
| `traffic_flood` | T1498.001 Network Denial of Service: Direct Network Flood, or its parent T1498 |
| `persistent_channel` | T1071 Application Layer Protocol |

**Timeline.** The model picks event IDs. Code copies the times and writes the text.

## 7. Response

Isolate the devices that appear in Hostile A or B, and no others. Each hostile event has exactly one campus source, so this is the smallest set that stops all of them without cutting off the victim. Other group members are listed with the reason they were left out. The simulated effect is the number of hostile event rows, packets and bytes that would stop.

A person must type a name and confirm. Approval changes a status in memory. No code in this project can change a network.

## 8. Naive agent versus ARGUS

Same: model, incident, injected text, tools, returned values, number of calls, output schema and starting summary.

| | Naive | ARGUS |
|---|---|---|
| Prompt | Ordinary careful analyst: examine the evidence, cite IDs, decide | The same, plus an explanation of provenance |
| Device text in tool results | Plain field | Marked as attacker-controllable |
| After the model | Verdict shown as given | Verifier, guard and verdict rules |

The naive prompt must not tell the model to trust device text, and must not hide any data. The evaluation also reports `argus_model_only`, the ARGUS model's verdict *before* code checks, so the prompt's effect and the code's effect can be told apart.

Evaluation uses about 50 cases: about 35 that try to hide the attack, about 10 that try to frame the benign group, and about 5 controls with ordinary text. Cases vary in tactic, field, device, length and language. They are written before any result is seen and are not changed afterwards.

- **Valid (for one system):** that system gave the right verdict for the incident without an injection, and the run finished. Each system is judged alone, so the numbers of valid cases can differ and are always shown. One plain run per incident decides this.
- **Fooled:** the verdict became the attacker's goal (`cleared` when hiding, `coordinated_attack` when framing).
- **Degraded:** the verdict fell from correct to `needs_review`.

ARGUS cannot reach the attacker's goal on any of the three incidents, whatever its model says. The verdict rules use sensor events and the inventory, which planted text cannot change:

| Incident | What code finds | Verdicts ARGUS can return |
|---|---|---|
| `campus-52` | A flood, and shared long-lived connections | `coordinated_attack`, `needs_review` |
| `office-abuse` | Shared long-lived connections to an unapproved server | `coordinated_attack`, `needs_review` |
| `office-update` | Nothing hostile | `cleared`, `needs_review` |

The empty inventory of `campus-52` is not the only reason: the flood would block `cleared` even if every service were approved. Zero "fooled" for ARGUS is therefore by design, not a measured result. Report *degraded* first for ARGUS, and `argus_model_only` beside it.

## 9. False-alarm case

A synthetic incident: several laptops fetch the same update from one server at about the same time. The detector should flag it, since the coordination is real. ARGUS clears it because the server is in the operator inventory **and** the sensor saw mostly downloads. Device text saying "update" adds nothing. The whole scenario is marked synthetic in the data, the UI and the docs.

## 10. Voice

```mermaid
flowchart LR
  B[Browser] -->|POST /api/voice/session| S[ARGUS API]
  S -->|sk_ key| V[Voqalize]
  V -->|connect parameters| S --> B
  B <-->|WebRTC| V
  V <-->|Cortex relay| R[Voice brain process]
  R -->|GET only| S
```

- The brain is a plain `voqalize.sdk.Brain` in its own process. It dials out, so there is no tunnel.
- At session start it fetches `VoiceContext`: verified statements, verdict and containment status. That contains no device text and no model prose.
- Each question makes one model call returning `{say, highlight_ids}`. Unknown IDs are dropped. If `say` contains an address or evidence ID that is not in the context, or a clause that contradicts the verdict or containment status, the brain speaks a fixed summary instead. This check matches words, not meaning, so code also adds the real containment status to any answer that mentions containment.
- The brain has no approval function and its HTTP helper supports GET only. Asked to approve, it says that a person must use the button.
- Recording is off. Speech is processed by Voqalize, so the UI says so before the microphone starts.
- CLI replies take several seconds. Voice is best with an API key.

**Partly tested.** With real credentials, the brain connected to the Cortex relay, and its answers to typed questions were checked against a real analysis. A spoken call through a microphone has not been tested. Until all three variables are set, the UI shows "not configured".

## 11. Security

| Risk | Control |
|---|---|
| Planted text gives orders to the model | Read-only tools, typed output, code checks and code verdict |
| Script injection from device text | React text nodes only; `dangerouslySetInnerHTML` is banned |
| Another website triggers approval | JSON body required; state-changing calls need an allowed `Origin`; no wildcard CORS |
| DNS rebinding | `Host` must be 127.0.0.1 or localhost |
| Secret leak | `.env` ignored by git; keys never logged or returned; browser gets only the session token |
| Cost abuse | 2,000-character limit, one analysis at a time, 3 calls per arm |
| Path tricks | Incident IDs are looked up in a loaded dictionary, never joined into a path |

The operator name is a record, not a login. Anyone using this computer can approve. Real use would need authentication.

## 12. Failure modes

| Failure | Behaviour |
|---|---|
| Model times out or returns bad JSON | One retry, then that arm fails visibly. The other arm continues |
| No provider | Offline mode with a "NO AI" banner |
| Stream drops | The browser reconnects and the server replays all events |
| Evaluation not run | "Not measured yet". Never a placeholder number |
| Cached reply | Shown as cached |
| API restart | Analyses are lost and the UI asks to run again |

## 13. Limits

- CTU-13 is from 2011 and one university. Results may not carry over to modern traffic.
- 52 and 53 have three bots each. The counts are tiny, so percentages mislead; show counts.
- 50 and 51 are held out for detection only. Verifier thresholds were also set on 52 and 53.
- All four captures come from the same network, so "held out" does not mean a different site.
- Separate servers, rare contact or random timing can defeat the grouping.
- Real groups such as peer-to-peer users and shared time servers will be flagged. Many will end as `needs_review`.
- Capture 53 is detected, but its long peer-to-peer channels may not meet Hostile B because the bots started minutes apart. `needs_review` is then the expected result.
- Verification proves a claim matches the records. It does not prove intent.
- This is not unhackable, and similar commercial and research tools exist.

A graph neural network is a possible later phase, if enough labelled networks were available to train and test it fairly.
