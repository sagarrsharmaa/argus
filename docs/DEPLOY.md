# Public demo

A static copy of the dashboard that replays recorded ARGUS runs. It has no backend, no key and no model call. The live app stays on your laptop: `make dev` or `make demo`.

## What is public

- The three incidents. The campus traffic comes from CTU-13. The office incidents and all device texts are synthetic.
- 18 recorded runs, six for each incident, with both agents' answers and events. The rule that chose the lies is in `selection_rule` in `frontend/public-demo/data/index.json`, and on the page under "Recorded ...".
- The evaluation reports from `reports/`, the model name and the recording time.

## What is not

- The API, voice, your Claude login, `.env`, the audit log, the model cache and the raw captures.
- Visitors cannot type a lie. Approval changes only their own page and is lost on reload.

## Rebuild

```
make public
```

This writes `frontend/dist-public/` and then scans it for keys, `.env` values, local paths, emails, outside addresses and unexpected files. If the scan fails, do not publish the folder.

To record again after the agents, incidents or reports change, run this first:

```
uv run python -m argus.export_public
```

It uses your configured model and reuses saved replies. It stops at 40 new model calls and writes nothing if a run fails. Run it again to continue.

## Deploy

Deploy the finished folder, never the repository. Vercel then has nothing to build:

```
vercel deploy frontend/dist-public --prod
```

`vercel.json` in that folder sets the security headers. Its source is `frontend/public-demo/vercel.json`.

A rebuild empties the folder, including the `.vercel` link that the command may leave there. Choose the same project when Vercel asks again.

After deploying, open the address in a private window, replay one lie and check that the browser console has no errors.
