# ASAPify backend

The API and the risk engine behind https://hack2skill-510921.web.app (frontend: `KRL-TEAM-PROJECT/ktp-asapify-fe`),
on Cloud Run in Jakarta, project `hack2skill-510921`. Every 10 minutes the engine reads Himawari-9 and GK2A over 65
peat regions of Sumatra and Kalimantan, rates each region SAFE < WARNING < ALERT (or NO_OBSERVABLE), asks a Gemini
agent to check an ALERT against NASA FIRMS, and lets an operator publish the alert to the team's Telegram group.

ASAPify is a hackathon prototype. Its thresholds are hypotheses checked on one night slot; it is not an operational
early-warning system.

## Development freeze, 15 October 2026

Development is frozen at this state for the Google Cloud AI Builder Cup submission (17 October 2026). Until the
submission, `main` only takes fixes for something broken in the live demo: no new features, refactors or dependency
upgrades. The backlog is at the end of this page.

## Status at the freeze

| Part | State |
|---|---|
| Live version | `gh-4177130` (`main` after #14), deployed by GitHub Actions on every merge that touches the API |
| Risk engine | Live since 14 Oct 2026. Cloud Scheduler `asapify-geo-tick` runs the worker every 10 minutes (minutes 5, 15, … 55): both satellites, contextual ΔBT, fusion, Fuzzy MAUT rules, state machine. ALERT needs a night view both satellites confirm; day, one satellite or disagreement stops at WARNING. VIIRS and NASA POWER only add support. See [ENGINE.md](docs/ENGINE.md) |
| Day archive | One document per WIB day since 14 Oct 2026 23:45 WIB (the first full day is 15 Oct); the map's day player and calendar read it |
| Verification agent | Gemini `geospatial_analyst` on Vertex AI with one tool, `fetch_firms_data`. Runs on entering ALERT and on the operator's Re-verify; hard daily quota (20) |
| Operator API | `/api/v1/operator/*`: regions, region detail, day archive, agent, verify, decision, operator access, Telegram groups, delivery status. Firebase ID token with `role=operator`; revocation checked |
| Public API | `/api/v1/public/*`: the map, region detail (24 h at most) and day archive for everyone, read-only, without operator emails or decision notes. `/api/v1/telegram/join` lists the group invite links. Responses are cached by the Hosting CDN (`s-maxage` 120 s, past days one day) |
| Alerts | Telegram group only: the bot posts each published alert in the linked group(s). Linked on 15 Oct 2026 ("ASAPify Notified"); `NOTIFICATION_MODE=live`. See [NOTIFICATIONS.md](docs/NOTIFICATIONS.md) |
| Operator access | Operators add and remove operators by email from the app's Admin tab (custom role `asapifyClaimsEditor`, `gcp/access-setup.sh`) |
| Storage | Firestore database `asapify` (holds the project's free tier); rules deny every direct browser access. Slot records expire after 30 days |
| Not built | Alert list and early close (`/operator/alerts*` return 503); WhatsApp, SMS, e-mail, push; backfill of days before 14 Oct |

Owner steps still open: save the group's invite link in the Admin tab (until then `/join` shows no group), and
publish one verified region to see an alert arrive in the group.

## Local

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q          # 147 tests, all offline
uvicorn main:app --host 127.0.0.1 --port 8080
```

`GET /api/v1/health` works without the cloud. Operator endpoints refuse requests without a token. There is no login
bypass, automatic demo seed or synthetic data in this service. Missing data returns `DATA_NOT_READY`, never `SAFE`.

## Documents

- [ENGINE.md](docs/ENGINE.md): the engine, its validation, cost and limits, and where the old `pipeline/` code went.
- [NOTIFICATIONS.md](docs/NOTIFICATIONS.md): the Telegram group, the outbox and the worker.
- [GCP.md](docs/GCP.md): resources, IAM and the first setup of a project.
- [CLOUDSHELL.md](docs/CLOUDSHELL.md): the Cloud Shell runner, image-only updates and automatic deployment.

The image installs `requirements-api.txt`. `tools/build_regions.py` rebuilds the regions from the KHG peat shapefile
in `tools/khg/`; `tools/set_operator.py` grants the very first operator.

## Backlog after the submission

1. Calibrate the ΔBT thresholds (3 K / 8 K) against more VIIRS nights and daytime slots, using the day archive; add
   night streaks and neighbour support.
2. Alert list and early close; a higher-resolution peat map for the "on peat" mark.
3. Backfill the day archive before 14 Oct 2026 from the satellites' public archives, if the cost is worth it.
4. Load-test the public reads and the Telegram path; an image retention policy in Artifact Registry.
