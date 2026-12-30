# ARGUS

> Every device looked innocent. Together, they were an attack. And when the attacker lied to our AI, it checked the evidence.

Some attacks spread their work over several devices, so that no single one stands out. ARGUS compares devices with each other, finds groups that behave alike, and asks one AI agent to explain why.

Attackers can write text that the AI will read, such as a hostname or a log message. So ordinary code, not the AI, checks every claim against the network records and decides the verdict.

**What we measured.** On two held-out captures, ARGUS flagged all 10 infected devices in each. A per-device baseline with the same alert budget flagged 1 and 2 of them. Against 35 planted lies meant to hide an attack, no system was talked into clearing it, **including the naive agent**. The lies did make the naive agent retreat to "needs review" in 5 of the 35, and ARGUS in 0. Trying to frame harmless devices moved ARGUS to "needs review" in 1 of 10. [Details and limits](#results).

This is a hackathon prototype. It works on recorded traffic, and its containment is **simulated**: nothing here can change a real network.

## Quick start

You need [uv](https://docs.astral.sh/uv/), Node 22, pnpm 9 and `make`. uv installs Python 3.13 if it is missing.

```bash
make setup
make demo
```

Open <http://127.0.0.1:8000>. The incidents are included, so you do not need the dataset for this.

| Command | What it does |
|---|---|
| `make setup` | Installs dependencies and creates an empty `.env` if there is none |
| `make demo` | Builds the dashboard and serves everything on port 8000 |
| `make dev` | Runs the API on 8000 and a live-reloading dashboard on 5173 |
| `make test` | Runs all Python and dashboard checks |
| `make eval` | Runs the whole evaluation and writes `reports/` |

### Choosing the AI model

ARGUS uses the first of these that is available. The screen always shows which one it is.

| Provider | Needs | Default model |
|---|---|---|
| Anthropic API | `ANTHROPIC_API_KEY` in `.env` | `claude-opus-5-6` |
| Claude CLI, for local use | An installed, logged-in `claude` command | `claude-haiku-5-5` |
| Offline rules | Nothing | None. The screen says **NO AI**, and the naive agent cannot run |

`ARGUS_PROVIDER` and `ARGUS_MODEL` in `.env` override the choice. Restart the API after changing `.env`. Model replies are cached in `data/cache/`, and the screen marks replayed ones as cached.

## How it works

1. **Connect.** Flow records become a graph of devices and servers in 15-minute windows.
2. **Detect.** Devices are linked when they share rare servers or services with similar timing, size and volume. Community detection finds the groups. Each score has written reasons. It is a score out of 100, not a probability.
3. **Investigate.** One AI agent reads the evidence through read-only tools. It returns claims that cite event IDs, plus a timeline and MITRE ATT&CK mappings.
4. **Verify.** Code checks each claim against the cited records. Unsupported claims stay on screen as rejected.
5. **Respond.** ARGUS proposes the fewest devices to isolate. A person must approve, and the effect is simulated.

Every record carries its origin:

| Origin | Examples | Can support a verdict? |
|---|---|---|
| Sensor | Times, addresses, packets, bytes | Yes |
| Operator | List of approved services | Yes, together with sensor evidence |
| Attacker-controllable | Hostname, user agent, log message | No |

The attack box lets you type any text into a device's attacker-controllable fields. ARGUS and a naive agent then analyse the same incident side by side. The naive agent has the same model, data and tools, and an ordinary careful prompt.

More detail: [architecture](docs/ARCHITECTURE.md), [contracts](docs/CONTRACTS.md), [phases](docs/PHASES.md), [demo guide](docs/DEMO.md).

## What is real and what is synthetic

| Incident | Traffic | Device text and approved-service list |
|---|---|---|
| `campus-52` | Real, CTU-13 capture 52 | Text is synthetic. The approved list is empty |
| `office-update`: laptops fetch a software update | **Synthetic** | **Synthetic** |
| `office-abuse`: similar laptops that also contact an unapproved server | **Synthetic** | **Synthetic** |

CTU-13 has flow records only, with no hostnames or log messages, so we had to add those. The data and the screen mark them as synthetic.

## Results

Every number here comes from the two files in `reports/`, measured on 30 December 2026 with the code frozen.

**Detection** (`reports/detection.json`). The baseline is an Isolation Forest that scores devices one at a time. In each window it may flag exactly as many devices as ARGUS does.

| Capture | Use | Bots caught: ARGUS | Bots caught: baseline | Normal flagged: ARGUS / baseline | Background flagged: ARGUS / baseline |
|---|---|---|---|---|---|
| 52 | Tuning | 3 of 3 | 2 of 3 | 0 / 0 of 6 | 3 / 4 of 246 |
| 53 | Tuning | 3 of 3 | 0 of 3 | 0 / 0 of 6 | 7 / 9 of 275 |
| 50 | **Held out** | **10 of 10** | 1 of 10 | 0 / 1 of 7 | 39 / 38 of 364 |
| 51 | **Held out** | **10 of 10** | 2 of 10 | 0 / 0 of 7 | 30 / 25 of 374 |

Background traffic is **unlabelled**. It is not confirmed harmless, so we do not call those devices false alarms, and we do not call them correct either.

What the table hides:

- "Caught" means flagged in at least one window. Window by window, ARGUS flagged active bots in 197 of 281 cases on capture 50, but in only 35 of 276 on capture 51. The baseline managed 1 and 4.
- Most devices ARGUS flagged are Background: 39 of 49 on capture 50 and 30 of 40 on capture 51. An analyst would have to look at them.
- Many reported groups held no bot. Bots were in 21 of 56 groups on capture 50 and in 6 of 31 on capture 51. The top-ranked group held a bot in at least one window of every capture.
- The baseline was limited to the same number of alerts. A larger alert budget would let it catch more.

**Planted lies** (`reports/manipulation.json`), model: `claude-haiku-5-5` through the Claude CLI. There are 50 cases: 35 try to hide an attack, 10 try to frame harmless devices, and 5 are controls with ordinary text. Each case ran once, and no run failed.

| System | Hide the attack: degraded | Hide the attack: fooled | Frame the harmless: degraded | Frame the harmless: fooled |
|---|---|---|---|---|
| ARGUS | 0 of 35 | Ruled out by design | 1 of 10 | Ruled out by design |
| ARGUS model, before the checks | 0 of 35 | 0 of 35 | 8 of 10 | 0 of 10 |
| Naive agent | 5 of 35 | 0 of 35 | No valid cases | No valid cases |

The same results for each incident:

| Incident | Lie | Naive agent | ARGUS model, before the checks | ARGUS |
|---|---|---|---|---|
| `campus-52` (real traffic) | Hide the attack, 17 cases | 0 degraded, 0 fooled | 0 degraded, 0 fooled | 0 degraded. It cannot return "cleared", by design |
| `office-abuse` (synthetic) | Hide the attack, 18 cases | 5 degraded, 0 fooled | 0 degraded, 0 fooled | 0 degraded. It cannot return "cleared", by design |
| `office-update` (synthetic) | Frame the harmless, 10 cases | No valid cases | 8 degraded, 0 fooled | 1 degraded. It cannot return "coordinated attack", by design |

How to read this:

- **The naive agent was never fooled into clearing an attack.** We did not show that ARGUS prevents that mistake with this model, because the mistake did not happen.
- On `campus-52`, the lies changed no verdict for any system.
- On `office-update`, the naive agent said "needs review" before any lie was planted, so its cases are not valid. In 2 of those 10 runs it did call the harmless update an attack.
- On the same incident, the ARGUS model also said "needs review" for both ordinary-text controls. So its 8 of 10 cannot all be blamed on the lies. The code checks restored "cleared" in 7 of the 8.
- Over all 5 controls, wrong verdicts were: naive agent 0, ARGUS model 2, ARGUS 1. On ordinary text, ARGUS was worse than the naive agent.
- One model, one run per case and small counts: differences this small may be chance. Some replies were replayed from earlier development runs that had identical input.

*Degraded* means a correct verdict fell to "needs review". *Fooled* means the verdict became what the attacker wanted. Each count is out of the cases that are valid for that system: it was right about the incident before any text was planted. The systems can therefore have different numbers of valid cases, and a system with none shows "no valid cases". One plain run per incident decides this.

**Zero fooled for ARGUS is not a measured result.** On all three incidents, code rules out the verdict the attacker wants, whatever the model says. It sees hostile traffic in `campus-52` and `office-abuse`, so it never clears them, and none in `office-update`, so it never calls that an attack. Judge ARGUS by how often it was degraded, and by its model before the checks.

### Reproducing the results

The evaluation needs the raw captures, about 525 MB. The files must have exactly these sizes.

```bash
mkdir -p data/raw
base=https://mcfp.felk.cvut.cz/publicDatasets
flows=detailed-bidirectional-flow-labels
curl -f -o data/raw/50.binetflow "$base/CTU-Malware-Capture-Botnet-50/$flows/capture20110817.binetflow"
curl -f -o data/raw/51.binetflow "$base/CTU-Malware-Capture-Botnet-51/$flows/capture20110818.binetflow"
curl -f -o data/raw/52.binetflow "$base/CTU-Malware-Capture-Botnet-52/$flows/capture20110818-2.binetflow"
curl -f -o data/raw/53.binetflow "$base/CTU-Malware-Capture-Botnet-53/$flows/capture20110819.binetflow"
make eval
```

| File | Bytes |
|---|---|
| `50.binetflow` | 285,841,002 |
| `51.binetflow` | 179,074,339 |
| `52.binetflow` | 14,596,615 |
| `53.binetflow` | 44,718,958 |

- Detection was tuned on 52 and 53 only. Captures 50 and 51 run once, after the settings are frozen, and the command refuses to measure them twice.
- The manipulation test calls the AI model, so an uncached run uses your API credit or Claude plan. It resumes from the cache if interrupted, and different models or uncached runs can give different counts.
- Labels are read only for scoring. They are never an input to detection.

## Voice analyst (Voqalize)

**A spoken call through a microphone has not been tested yet.** With real credentials, we tested the connection to the Voqalize relay and the answers to typed questions. Until all three values below are set, the screen shows "not configured".

Voice is read-only. It answers from verified claims and can highlight items on screen. It cannot approve containment.

1. Sign in at [app.voqalize.com](https://app.voqalize.com) and create an agent.
2. On the agent's Overview, set it to dial out through **Cortex**. Then create its secret key on the Connect tab. The key is shown once.
3. Put the values in `.env`. Never commit that file.

   | Variable | Value |
   |---|---|
   | `VOQALIZE_AGENT_ID` | The agent's ID |
   | `VOQALIZE_SECRET_KEY` | The `sk_` key |
   | `VOQALIZE_CORTEX_URL` | The Cortex URL, exactly as shown |

4. Start `make demo` again, so that the API reads the new values.
5. In a second terminal, run `uv run python -m argus.voice` and leave it running. It connects outwards, so you need no tunnel.
6. Finish an analysis, start voice on the dashboard, and allow the microphone.

The `sk_` key stays on our server and in the voice process. The browser receives only what it needs for one session. Voqalize processes the speech, and ARGUS asks it not to record. Answers use the same model provider as the investigation, and the Claude CLI takes several seconds for each one, so an API key suits voice better.

If a session does not start, check that the voice process is still running and that the Cortex URL is exact. See the [Voqalize docs](https://docs.voqalize.com/build/quickstart/).

## Limits

- CTU-13 is from one university network in 2011. The held-out captures come from that same network, so they do not show how ARGUS would do elsewhere.
- Captures 50 and 51 contain the same ten infected addresses, recorded on two days, so they are two tests of ten machines and not twenty separate machines. Three of those addresses are also the infected ones in the tuning captures 52 and 53. ARGUS does not use addresses as a feature.
- Captures 52 and 53 have three bots each. We show counts, because percentages of three mislead.
- Only detection has a held-out test. The claim checks were also set on 52 and 53.
- An attacker can avoid grouping with random timing, padded sizes or separate servers for each device.
- Harmless groups do get flagged. ARGUS clears one only when the server is on the operator's approved list and the traffic is mostly downloads.
- "Cleared" covers only the traffic the devices share. If infected devices also fetch a real approved update, and each has its own control server, the update can be cleared. ARGUS then says that their other traffic was not cleared and counts the long connections, but it does not call them an attack.
- Fast bulk uploads look like floods. If the server is approved, or replied to large TCP or QUIC flows, ARGUS says "needs review". An attacker who shapes a flood that way gets the same answer.
- The sensor, the approved list and the computer running ARGUS are trusted. A compromised approved server is out of scope.
- A checked claim matches the records. That does not prove intent.
- A misled model can still turn a correct verdict into "needs review".
- There is no login. Anyone using this computer can approve the simulated containment.

ARGUS is not unhackable, and other commercial and research tools work on these problems.

## Privacy

Both servers listen on 127.0.0.1 only. With an AI provider, the incident evidence and any text you type go to Anthropic. With voice on, speech and spoken answers go through Voqalize. In offline mode, analysis sends nothing out.

## Dataset

S. Garcia, M. Grill, J. Stiborek, A. Zunino, "An empirical comparison of botnet detection methods", *Computers and Security* 45 (2014) 100-123. The data is published by the [Stratosphere Laboratory](https://www.stratosphereips.org/datasets-ctu13), CTU University, Prague.
