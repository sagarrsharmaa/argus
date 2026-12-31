# BLACKBOX simulator

The simulator is the source of every number BLACKBOX shows. It is not a recording and not a
script: a system, some faults and a few general rules go in, and what happens comes out. The same
input always gives the same output. Code: `backend/blackbox/`. To reproduce the
tables of results, all but the one headed "Changed" and "Result", which came from separate runs:

    uv run python -m blackbox.experiments

## The rules

They are the same for every service and every call. Time moves in ticks of 100 ms. Amounts are
expected values ("80.3 requests in progress"), not dice rolls.

1. **Workers and lines.** A service works on a limited number of requests at once. The rest wait
   in a line of limited length, first come, first served. When the line is full, new requests are
   turned away at once.
2. **Waiting on others keeps you busy.** A worker is held for its own work plus all the time it
   waits for the services it calls, and so is the pooled connection it uses. A slow callee
   therefore shrinks the capacity of its caller. Requests inside = throughput x time inside
   (Little's law).
3. **Timeouts.** Everybody who joins a line waits as long as the line takes. The work after it
   varies around its mean (Erlang distribution, four stages). An answer that comes after the
   timeout is a failure for the caller. The callee does not know this and finishes the work
   anyway. `wasted_rps` counts such calls.
4. **Retries are real load.** A failed attempt comes back after its backoff, up to the configured
   number of attempts and within the retry budget if there is one.
5. **Packet loss.** The caller waits for the full timeout. Half of the losses are requests that
   never arrive, half are answers to work that was already done.
6. **Circuit breaker.** Closed, until the average failure share passes the threshold; open, so
   calls fail at once; half open, so a few probes pass; then closed or open again.
7. **Cache.** A miss, an error or a timeout at the cache sends the read to the database.
8. **Critical or not.** If a critical call fails, the request fails. If another call fails, only
   its time is lost.
9. **A crash** loses everything the service was holding. Callers see that at once and may retry.
10. **Nothing disappears.** Every request ends as success, failure or still open. Tests check it.

Faults and fixes only change the inputs of these rules, such as latency, workers or attempts. No
rule knows about a scenario, about "collapse" or about "recovery".

`Simulation.snapshot()` and `Simulation.resume()` continue from any moment with other settings
without touching the original run.

## The shop

Users call the gateway, which calls auth and then orders. Orders asks Redis, then PostgreSQL, then
payments. Payments calls notifications.

| Setting | Value | Why it is plausible |
|---|---|---|
| Traffic | 800 requests/s | a mid-size shop; orders is 46% busy |
| Gateway | 4 replicas, 1,000 requests each, 5 ms | proxies are asynchronous and hold many requests |
| Auth | 2 x 50 workers, 10 ms | a token check |
| Orders | 4 x 50 workers, 20 ms own work | a common thread-pool size for blocking services |
| Orders line | 1,000 per replica | long, but servers often allow it: Tomcat accepts 8,192 connections and gunicorn's backlog is 2,048 by default |
| Payments | 4 x 100 workers, 60 ms | an external provider sits behind it |
| Notifications | 2 x 50 workers, 20 ms, not critical | a hand-over to a mail provider |
| Redis | 1 ms, 90% hits, 50 ms timeout, no retry | a cache should be given up on quickly |
| PostgreSQL | 32 queries at once, 8 ms; 20 connections per orders replica | about 32 cores; a usual pool size |
| Gateway to orders | 1 s timeout, 3 attempts, 100 ms backoff, then 200 ms | common client settings |
| Orders to payments | 1 s timeout, 3 attempts, the same backoff | the same |
| Users | wait up to 10 s, do not retry | cautious: real users who reload make it worse |

## The Retry Storm

From second 30 to 90: 30% more traffic, Redis 100 ms slower, 5% packet loss at payments. The run
lasts 240 seconds. "Check" is a second, independent simulation (`reference.py`) that follows single
requests with random service times.

| Faults | Failed | Slowest wait | Recovers after | Class | Check: failed | Check: recovers |
|---|---|---|---|---|---|---|
| Traffic | 0.0% | x1.0 | 0 s | harmless | 0.0% | 0 s |
| Redis | 0.0% | x1.4 | 0 s | localized | 0.0% | 0 s |
| Payments | 0.0% | x1.4 | 0 s | harmless | 0.0% | 0 s |
| Traffic + Redis | 0.0% | x1.4 | 0 s | localized | 0.0% | 0 s |
| Traffic + payments | 0.0% | x1.4 | 0 s | harmless | 0.0% | 0 s |
| Redis + payments | 0.0% | x1.7 | 0 s | localized | 0.0% | 0 s |
| All three | 97.8% | x17.5 | never | catastrophic | 97.8% | never |

**Why it collapses.** The Redis timeouts and the lost payment calls each hold an orders worker for
longer. Together they cut the capacity of orders from 1,756 to 888 requests/s, while 1,040 arrive.
The line grows. About 5 seconds in, the wait passes the gateway's 1 s timeout, and it retries.
Orders now receives over 3,100/s.

**Why it stays down.** After second 90 nothing is broken and orders can handle 1,756/s again. But
the line is full, so every request waits 2.3 s and every answer comes too late. Retries turn 800
requests/s into 2,400/s, which keeps the line full. Orders works at full speed, and all of it is
wasted. The same system with the same load and an empty line is healthy. With no retries at all,
it recovers 4 seconds after the faults end.

### Fixes

Each fix is applied at second 120 to a copy of the collapsed system. All are judged over the same
period, from second 120 to 300.

| Change at second 120 | Failed after it | Recovers after | Class | Check: failed | Check: recovers |
|---|---|---|---|---|---|
| Do nothing | 100.0% | never | catastrophic | 100.0% | never |
| Attempts 3 to 2 | 7.9% | 16 s | degraded | 10.4% | 19 s |
| Attempts 3 to 1 | 2.2% | 4 s | degraded | 2.9% | 4 s |
| Backoff 100 ms to 1 s | 100.0% | never | catastrophic | 100.0% | never |
| Backoff 100 ms to 5 s | 2.1% | 6 s | degraded | 0.5% | 3 s |
| Retry budget 10% | 2.3% | 4 s | degraded | 3.0% | 5 s |
| Breaker on gateway to orders | 9.8% | 16 s | degraded | not covered | not covered |
| Breaker on orders to payments | 100.0% | never | catastrophic | not covered | not covered |
| Database pool 20 to 40 | 100.0% | never | catastrophic | not covered | not covered |
| Database pool 20 to 4 | 100.0% | never | catastrophic | not covered | not covered |
| Orders replicas 4 to 5 | 100.0% | never | catastrophic | 100.0% | never |
| Orders replicas 4 to 6 | 1.8% | 6 s | degraded | 2.0% | 5 s |
| Orders replicas 4 to 8 | 0.3% | 2 s | degraded | 0.6% | 2 s |
| Gateway admits 600/s | 100.0% | never | catastrophic | 100.0% | never |
| Gateway admits 400/s | 51.2% | never | catastrophic | 51.7% | never |
| Gateway admits 400/s for 15 s | 6.1% | 15 s | degraded | 6.5% | 15 s |
| Orders admits 1,500/s | 5.5% | 12 s | degraded | 5.8% | 11 s |
| Orders line 1,000 to 100 | 0.7% | 1 s | harmless | 1.1% | 1 s |
| Budget and 6 replicas | 0.9% | 2 s | degraded | 1.8% | 3 s |
| Budget and line 100 | 1.3% | 0 s | degraded | 1.2% | 1 s |

A fix works if it brings the load on orders below its capacity, or makes the line short enough to
answer in time. Half measures do nothing: with 5 replicas the capacity is 2,195/s, still less than
the 2,400/s that arrive. "Gateway admits 400/s" cures orders, but keeps turning half of the users
away. As the collapse is total, no fix can score worse than doing nothing here.

### What it depends on

| Setting | Failed | Recovers after | Class | Check: failed | Check: recovers |
|---|---|---|---|---|---|
| No retries anywhere | 31.2% | 4 s | cascading | 30.4% | 4 s |
| Gateway attempts: 1 | 32.6% | 4 s | cascading | 33.1% | 5 s |
| Gateway attempts: 2 | 36.9% | 16 s | cascading | 38.6% | 18 s |
| Gateway attempts: 3 or 4 | 97.8% | never | catastrophic | 97.8% | never |
| Line of 100 per orders replica | 5.0% | 0 s | degraded | 6.3% | 1 s |
| Line of 250 per orders replica | 31.5% | 2 s | cascading | 31.6% | 1 s |
| Line of 500 to 2,000 per orders replica | 97.8% | never | catastrophic | 97.8% | never |

**The order of the line matters most.** If waiting requests were served in random order, some
would be lucky and answered in time. In the check simulation the same storm then fails 27.7% and
ends by itself 12 seconds after the faults. This model assumes first come, first served, the usual
behaviour of a request queue.

**Other values.** Changing one of 16 settings by 10% or 20% keeps the lasting collapse in 62 of 64
runs. Only 20% less traffic or 20% more orders workers prevent it. Changing all 16 at once and at
random keeps it in 191 of 200 runs at up to 10%, and in 152 of 200 at up to 20%. Ticks of 25 to
200 ms give the same result (97.75% to 97.81% failed).

**Three faults are not the only way in.** One strong push is enough: 15% packet loss at payments,
2.3 times the traffic, or a 20-second crash of payments each end in the same lasting collapse.

## Finding other small problems that do the same

The search (`discover.py`) takes a list of 31 small problems that we wrote: seven kinds, at the
places where each is possible. It tests them on copies of the shop, with no AI:

1. **Alone.** A problem gets the strongest step of its list that is still harmless at 1.5 times the
   strength. If no step is, the problem is left out and never combined.
2. **In pairs,** all of them.
3. **In threes,** except those around a pair that already does harm.

By default 2 of the 31 are left out: lost calls and errors at the gateway, where even the weakest
step (1%, so 1.5% with the margin) fails too many requests. The number depends on the settings: with
a gateway limit of 850 requests/s it is 3, because extra traffic goes too.

| Shop | Tested | Left out | Kept the shop down | Only hurt customers for a while |
|---|---|---|---|---|
| As it is | 3,963 of 3,963 | 2 of 31 | 92, the Retry Storm among them | not counted here |
| Orders line 1,000 to 100 | 3,963 of 3,963 | 2 of 31 | none | 177, at worst 42% of orders failed |

**The result:** Redis 100 ms slower and 5% lost calls to PostgreSQL. In the 240-second run, 98.2% of
requests fail and it never recovers. To be shown, a combination must stay down in that run and in at
least 6 of 8 runs with one setting changed by 10% (here 8), and everything smaller in it must be
harmless, also at 1.5 times its strength. If the check simulation covers it, that must agree too, as
it does here. Smaller groups come first. This pair still stays down at 90% of its strength, but not
at 80%. It is the only one of the 92 that passes all checks. It shares the slow cache with the Retry
Storm, so it is a simpler way into the same collapse and not a new kind of failure.

**It depends on our list and on the shop.** Other lists or strengths give another result, or none:

| Changed | Result |
|---|---|
| Slowness starts at 80 ms, not 100 | Orders 80 ms and payments 80 ms slower |
| Slowness up to 150 ms, loss up to 10%, traffic up to x1.4 | Redis 150 ms slower, 5% lost calls to PostgreSQL |
| Margin 1.4 instead of 1.5 | the same pair |
| Margin 1.7 or 2 | none passed every check (64 and 48 had kept the shop down) |
| 5% less traffic, or 10% fewer or more orders workers | the same pair |
| 5% more traffic | none passed every check (76 had kept the shop down) |
| 5 orders replicas instead of 4 | none passed every check (25 had kept the shop down) |

- Most of the 92 are relatives that all push orders over its limit. They are not 92 weaknesses.
- The search uses short runs (85 seconds from the first problem, 200 ms ticks). Only what kept the
  shop down gets the long run and the checks, until one passes or 20 seconds are over.
- The search itself stops after 60 seconds, and then says how many of the combinations it tested.
  On a busy laptop it does not always finish. Pairs come before threes.
- "None" is about this list, these strengths and this model. It does not mean that the shop is safe.
- The check simulation cannot follow every problem or every changed setting. A result that it does
  not cover is marked as not checked.

## The score

A service or the user experience is healthy with under 1% failures and under twice the normal
wait. A service is *saturated* if requests wait in its line at least as long as they are worked
on, and *critical* if it fails half of them. The class starts from what users felt:

- **Catastrophic:** half of all requests failed, or half still fail at the end.
- **Cascading:** 10% failed, and a service that no fault touched got sick.
- **Degraded:** 1% failed, or answers took twice as long.
- **Localized:** a service was sick for 5 seconds, users were fine. **Harmless:** nothing was sick.

**Blast radius:** of all services that no fault touched directly, the share that got sick anyway.
**Spread path:** the order in which neighbouring services fell ill, here Redis, orders, gateway.

Shares of failed requests count from the first fault, or from the change, to the end of the run.
They can only be compared between runs with the same period; `compare()` enforces that. The class
depends on the period too: with one gateway attempt, the same outage is "catastrophic" over 120
seconds and "cascading" over 240. Never compare classes from runs of different length.

## What the model leaves out

- **Chance.** No random bursts, so a service shows no line until it is truly full. This is the
  largest known gap. With 10% packet loss at payments alone, orders is 95% busy: this model says
  it holds, the check simulation tipped into collapse in 6 of 6 runs. At 9% (89% busy) both agree
  that it holds. Do not trust a "survives" above about 90% busy.
- **Order of requests.** Requests are flows. Whether an answer comes in time is set when an attempt
  starts, from the line at that moment. Waiting further down the chain counts as varying work.
- **Two sets of books.** User totals and service totals are counted separately. A sudden overload
  is noticed one tick late, so users can show a few more successes than the gateway. In 600 random
  runs the largest such gap was 275 requests (0.6%), except when traffic jumped 10,000-fold for
  a moment: then it reached 8.7%.
- **Tail latency.** Waits are means. There is no 99th percentile, as the parts of a request cannot
  simply be added up for it. Use the share of late answers instead.
- **Cancelling.** Work is never cancelled when the caller gives up. Systems that pass deadlines on
  waste less.
- **TCP.** Real packet loss is often repaired by a resend after some 200 ms. Here the call is lost.
- **Database contention, a cold cache, garbage collection, CPU and memory.** A cache is warm again
  as soon as its fault ends.
- **Differences between replicas.** All replicas of a service are alike and share the load evenly.
- **Start-up time.** New replicas and new settings work at once. Real scaling takes longer.

The check simulation covers the gateway and orders only. It has no circuit breaker, no connection
pool, and no lines at the services that orders calls.
