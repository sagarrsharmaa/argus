# BLACKBOX

> Break a shop. Find out why it stays down. Fix it only when you say yes.

BLACKBOX is a prototype of a crash investigator, on a simulated shop. You break the shop and watch the failure spread. BLACKBOX then looks for what started it and what keeps it down, tests fixes on copies before you approve one, and asks you before it changes anything. Voice can drive every step. Spoken approval is not tested yet.

The shop is **simulated**. Nothing here can touch a real system. This is a hackathon prototype.

## Quick start

You need [uv](https://docs.astral.sh/uv/), Node 22, pnpm 9 and `make`. uv installs Python 3.13 if it is missing.

```bash
make setup
make demo
```

Open <http://127.0.0.1:8000> and press **Break it**.

| Command | What it does |
|---|---|
| `make setup` | Installs dependencies and creates an empty `.env` if there is none |
| `make demo` | Builds the screen and serves everything on port 8000 |
| `make dev` | Runs the API on 8000 and a live-reloading screen on 5173 |
| `make voice` | Connects the voice, next to `make demo` or `make dev` |
| `make test` | Runs all Python and screen checks |
| `make eval` | Tests the investigator on incidents whose cause it is not told |
| `make public` | Builds and checks the public copy in `frontend/dist-public`. Uploads nothing |

## What happens

1. **Break.** Three small problems hit the shop at once for a minute of shop time: more customers, a slower cache and some lost calls. Then they end, but the shop stays down.
2. **Why.** This starts by itself, or when you ask. Rules and the AI name suspects. Code tests each one, and only a test can confirm or reject it.
3. **Fixes.** Each fix is tried on a copy of the shop as it is now. The failures are shown too.
4. **Approve.** Only you can apply a fix. If the shop has changed since the test, the offer no longer counts and the fixes are tested again. An offer also runs out after five minutes of shop time. While the page is open, it is then tested again by itself, up to ten times.
5. **Result.** The live shop is measured, and the prediction is shown next to what really happened. If it did not recover, BLACKBOX says so.
6. **Break it again** and see whether the fix holds.

With the storm, one false log line is planted that blames the database. The list of events labels it as planted. The investigator is not told that, and has to find out from the measurements.

### Find a hidden weakness

On a healthy shop, BLACKBOX can also look for trouble before it happens. On copies of the shop, it tests each small problem from a fixed list alone. It then combines only those that stay harmless at 1.5 times their strength, in pairs and in groups of three. It leaves out groups of three that contain a pair which already does harm. It shows one combination whose parts were harmless alone but kept the shop down together. If the time runs out, it says how many it tested. You can then run that combination on the simulated shop. This needs no AI, and it finds nothing outside its list.

### Who decides what

| | AI | Code | You |
|---|---|---|---|
| Names suspects and ideas for fixes | Yes | Adds what the AI missed | |
| Every number, verdict and test result | | Yes | |
| Changes the live shop | | | Only after your yes |

The investigator sees measurements, settings and log lines. It never sees which faults were put in.

## Choosing the AI model

The first of these that is available is used. The screen shows which one.

| Provider | Needs | Default model |
|---|---|---|
| Anthropic API | `ANTHROPIC_API_KEY` in `.env` | `claude-opus-5-6` |
| Claude CLI, for local use | An installed, logged-in `claude` command | `claude-haiku-5-5` |
| Fixed rules | Nothing | None. The screen says **NO AI** |

`BLACKBOX_PROVIDER` and `BLACKBOX_MODEL` in `.env` override the choice. Restart after changing `.env`. If the AI is off, slow or fails, fixed rules name the suspects, and the tests and fixes work the same way.

## Voice (Voqalize)

**Approving a fix by voice has only been tested in text.** Spoken calls so far were short and on earlier versions. Until all three values below are set, the screen shows "not configured".

1. Sign in at [app.voqalize.com](https://app.voqalize.com) and create an agent.
2. On the agent's Overview, set it to dial out through **Cortex**. Then create its secret key on the Connect tab. The key is shown once.
3. Put `VOQALIZE_AGENT_ID`, `VOQALIZE_SECRET_KEY` (the `sk_` key) and `VOQALIZE_CORTEX_URL` in `.env`. Never commit that file.
4. Restart `make demo`, and run `make voice` in a second terminal.
5. Start the voice on the screen and allow the microphone.

| Say | What happens |
|---|---|
| "Break it" | The three problems start |
| "Find out why" | The investigation starts. If the problems end by themselves within 20 seconds, it waits for that |
| "What now?", "Help" | Where you are, and the one next step |
| "What did you find?", "Is it the database?" | Answers from the test results |
| "Prove it", "What's the proof?" | The evidence for the cause |
| "What can we do?" | The best tested fix |
| "Save it", "Fix it" | The next step: investigate, or read the tested fix back |
| "Apply it" | The exact fix is read back. Nothing changes yet |
| "Yes, apply it" | Applies that fix |
| "Is it fixed?" | What the live shop shows |
| "Can it break again?" | What a new storm does with the fix in place |
| "Find a hidden weakness", "Stop looking" | Starts or stops the search on copies of the shop |
| "What did you find?" after a search | The problems that keep the shop down together |
| "Run it on the shop" | Those problems start in the simulated shop |
| "Break it again" | The same problems as last time |
| "Start over", "Reset" | A fresh, healthy shop |

A yes counts only as your very next sentence, within 30 seconds, after you heard the fix to the end. Only a clear "yes", "yes, I do", "yes, apply it", "I approve" or "confirm" counts. "I do", "go ahead", "okay", "haan" and "I'm not sure" make it ask once more. Everything else changes nothing.

## Limits

- The tests run in the same model that made the incident. They say nothing about how a real shop would behave.
- Fixes are tested as if conditions outside stay as they are now.
- There is no login. Anyone using this computer can approve a fix in the simulated shop.
- **Do not host this full version publicly.** Without a login and limits, any visitor could change the shop and spend your AI and voice credits.
- **For visitors there is a public copy** of static files. The same simulator and fixed rules run inside each visitor's browser, with a shop of their own. It leaves out the AI, the voice and the search for a hidden weakness. See [Deployment](docs/DEPLOY.md).

## Privacy

The server listens on 127.0.0.1 only. Without an AI provider and without voice, nothing is sent out.

- **AI:** the simulated measurements and your questions go to Anthropic.
- **Voice:** what you say and what BLACKBOX answers go through Voqalize. According to [its documentation](https://docs.voqalize.com/overview/status) (read in December 2026), sessions are processed and stored in India. It stores the session record, its logs and all events of the call, and **these include the transcript**. It stores audio only when a call is recorded, and BLACKBOX asks for no recording in every call. That page gives no time after which the data is deleted.

Do not say anything private in a call.

## More

- [How the simulator works](docs/BLACKBOX_SIMULATOR.md), with its rules, results and checks
- [Deployment](docs/DEPLOY.md)
