# Thermor – French audio feedback pipeline

Containerized web app that takes French customer recordings, **transcribes them locally**
(no audio or text leaves the machine), stores the transcripts, then analyses each one for:

- **Intentions** (why the customer called: breakdown, SAV request, warranty, information…)
- **Appréciation** (customer sentiment, a 1–5 score plus positive / neutral / negative)
- **Catégories de retour** (what the feedback is about: product quality, comfort, energy use, noise, SAV delays…), each with its own **sous-catégories**
- Two marketing axes, each with categories and sub-categories, and the sentence that expresses them:
  - **Attitude**: opinion on the brand and products, alone or against competitors ("Thermor est moins bon que Daikin sur les clims")
  - **Comportement**: buying behaviour ("je n'achète que…", "je ne commande plus de… car…")

## Architecture

```
browser ──► web (FastAPI + UI, :18600) ──► Postgres (recordings, transcripts, analysis)
                    │                         ▲
                    └─► Redis queue ──► worker: Whisper ► dictionary ► LLM check ► analysis
                                              │                        │
                                              │                   ollama (local LLM)
                                              │
                         volumes: audiodata (original files), models (cached weights)
```

| Service | Role |
|---|---|
| `web` | Upload (single file, many files, a folder or a `.zip`), list / search / filter, detail view with audio player and timestamped transcript, CSV export |
| `worker` | Transcribes with **faster-whisper** (`language=fr`, VAD to skip silence/hold music), then runs the analysis. Scale with `WORKER_REPLICAS` |
| `db` | PostgreSQL 16 |
| `redis` | Job queue (RQ) |
| `ollama` | Local LLM used to verify each transcript right after speech-to-text (not exposed on the host) |

Each recording moves through `queued → transcribing → verifying → analysing → done` (or `error`, with the
reason shown in the UI). Duplicate files (same SHA-256) are detected and skipped.

## Quick start

```bash
cp .env.example .env            # set AUTH_PASSWORD, API_TOKEN, POSTGRES_PASSWORD, WHISPER_MODEL…
docker compose up -d --build

# one-time: download all models into the `models` volume (~1.5 GB for "small")
docker compose run --rm worker python -m app.download_models
# one-time: download the verification LLM into the `ollama` volume (~3 GB for qwen3.5:4b)
docker compose run --rm ollama-pull

# then, to guarantee the stack never goes online again:
#   set HF_HUB_OFFLINE=1 in .env  and  docker compose up -d
```

Open http://localhost:18600 and log in with `AUTH_USERNAME` / `AUTH_PASSWORD` from `.env`.
The **?** button in the header opens a step-by-step guide; its texts are in `app/app/static/help.js`.

Try the app without any model: set `PIPELINE_MODE=fake` in `.env` (instant stub output).

### GPU (optional, much faster for large models)

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```
Defaults to `large-v3` in float16. Requires the NVIDIA Container Toolkit.

### Choosing the Whisper model

| `WHISPER_MODEL` | French quality | CPU speed (rough) |
|---|---|---|
| `small` (default) | good | ~0.5–1× real time on 4 cores |
| `medium` | better | ~2–3× slower than small |
| `large-v3` | best | GPU recommended |

Phone-quality audio (8 kHz) benefits noticeably from `medium` or `large-v3`.

## Business dictionary (Thermor + competitors)

Whisper does not know brand names: "Thermor" comes out as "terre mort", "Aéromax" as
"aéro max", "Cozytouch" as "cosy touch". The app ships a dictionary of **322 terms**
([`config/vocabulary.yml`](config/vocabulary.yml)) built from the public sitemaps and menus of
thermor.fr, atlantic.fr, noirot.fr, acova.fr, ariston.com and daikin.fr, plus competitor brands,
Thermor services (Cozytouch, LU7, SAV Express, Simul'home…) and technical words (ECS, ACI hybride,
stéatite, MaPrimeRénov'…).

It is used twice:

1. **During transcription**: terms ticked *Whisper* (~45 terms, Thermor first) are passed as
   `hotwords`, which biases Whisper toward the right spelling on every 30 s window.
2. **After transcription**: the raw Whisper text is kept, then corrected:
   - known wrong transcriptions (*variantes*), e.g. `terre mort → Thermor`
   - spelling differences in accents, spaces, hyphens and spoken numbers, e.g. `ingénio cinq → Ingenio 5`
   - near-misses (≥ 90 % similar) for Thermor names, brands and Whisper terms, e.g. `Thermort → Thermor`

Common words that are also product names (Toscane, Majorque, Blinde, Evolution…) have
*Correction* unticked so ordinary sentences are never rewritten.

In the UI, open **Dictionnaire métier** to search, add terms or variants, tick/untick options, and
test a sentence. From a recording, *"Un mot est mal transcrit ?"* adds a variant in one step.
**Ré-appliquer à toutes les transcriptions** re-corrects everything without re-transcribing.
Corrected words are highlighted in the transcript (hover to see what Whisper wrote).

Refresh the product lists from the websites (run on a machine with internet access):

```bash
pip install requests pyyaml
python tools/build_vocabulary.py --dry-run   # list new product names
python tools/build_vocabulary.py             # append them to config/vocabulary.yml (review: true)
```
then click **Importer les nouveaux termes** in the UI. Existing terms and your edits are kept.
The database is the live copy; **Export YAML** downloads it to put back in `config/`.

## LLM verification layer (right after speech-to-text)

Processing order for every recording:

```
Whisper (hotwords) ► dictionary corrections ► local LLM proofreading ► dictionary again ► analysis
```

The LLM (Ollama, default `qwen3.5:4b`, runs on CPU; set `LLM_MODEL` for a bigger one on GPU)
receives the transcript in blocks of 15 segments plus the Thermor glossary, and may only fix
speech-recognition errors (misheard words, brand names, homophones). It must not rephrase,
summarise or add anything, and answers in a strict JSON schema.

Guardrails: a proposal is **refused** and the original kept when it is less than 70 % similar
to the original (`LLM_MIN_SIMILARITY`) or changes its length a lot, or adds or removes more than 2 words in one place. Every accepted change and
every refused proposal is stored and shown in the recording view (green highlight = LLM,
yellow = dictionary), so you can audit what the LLM did. If Ollama is down or the model is not
downloaded, the recording is processed anyway and flagged "non vérifié"; the KPI bar shows
the LLM state. Re-run with **Ré-appliquer dictionnaire + LLM** (one recording) or
**Ré-appliquer à toutes les transcriptions** (all), without re-transcribing. Disable with `LLM_VERIFY=0`.

## Customising the analysis

Intents, categories, marketing axes and their sub-categories are managed in the **Administration** tab: add, rename,
describe, deactivate, delete, or move a sub-category to another category. They are classified
**zero-shot** (multilingual NLI model `MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`),
so nothing needs training. The *description* is what the model compares with the transcript.

- Changes apply to the next analysis, without a restart. Click **Ré-analyser tous les appels** to
  apply them to past recordings (analysis only, no re-transcription). A rename shows at once everywhere.
- Each description is tested against short passages (about 30 words). Write a full, precise sentence
  ("Il y a une fuite d'eau."): broad subjects ("la qualité du produit") match almost anything or nothing.
  Several wordings can be separated by " / "; the best one counts.
- Nothing is assigned below the threshold, so a recording can have no intent or category at all.
- A category is found through its own description or through one of its sub-categories. The categories of
  the marketing axes are only found through their sub-categories.
  The matching passage is stored, shown in the recording view and exported.
- Deleted items stay on past recordings until these are re-analysed.

The database is the live copy. [`config/labels.yml`](config/labels.yml) fills the lists that are
empty at startup, and still holds the score thresholds. Its sub-categories and marketing axes are a starting proposal, to adapt to your needs.

Sentiment uses `cmarkea/distilcamembert-base-sentiment` (French reviews, 1–5 stars), averaged
over the call.

Both are a starting point. Once a few hundred Thermor calls are labelled, a fine-tuned
classifier (e.g. CamemBERT) will be more accurate; swap it in `app/app/analyze.py`.

## Authentication

Everything (UI, API, audio, exports, `/docs`) requires a login. Only `/login`, `/style.css` and `/health` are public.

| `.env` | |
|---|---|
| `AUTH_USERNAME`, `AUTH_PASSWORD` | Shared login for the UI. Password: 12 characters minimum; if it is missing or too short, nobody can log in |
| `API_TOKEN` | For scripts, sent as `Authorization: Bearer <token>`. 32 characters minimum, empty = disabled. Gives full API access |
| `SESSION_HOURS` | Session length (default 12) |

Generate values with `openssl rand -hex 16` (password) and `openssl rand -hex 32` (token), then apply with
`docker compose up -d web`. Changing the username or password logs everyone out.

After 10 failed logins from one IP address, that address is blocked for 15 minutes. On a server, serve the app
over HTTPS only: the reverse proxy must send `X-Forwarded-Proto` and `X-Forwarded-For` (nginx-proxy does by
default), and the app port must not be reachable directly from the Internet.

## API

| Method | Path | |
|---|---|---|
| POST | `/api/recordings` | multipart `files` (one or many; `.zip` unpacked), optional `batch_name` |
| GET | `/api/recordings` | filters: `status`, `sentiment`, `intent`, `category`, `subcategory`, `attitude`, `attitude_sub`, `behavior`, `behavior_sub`, `batch_id`, `q` |
| GET | `/api/recordings/{id}` | full transcript, segments, scores |
| GET | `/api/recordings/{id}/audio` | original file |
| POST | `/api/recordings/{id}/reprocess?step=all\|correction\|analysis` | |
| DELETE | `/api/recordings/{id}` | deletes record and audio file |
| POST | `/api/reanalyse` | re-run analysis on everything |
| POST | `/api/recorrect` | re-apply dictionary + LLM verification to every transcript, then re-analyse |
| GET | `/api/llm` | LLM reachable / model downloaded |
| GET/POST | `/api/vocabulary` | list (`q`, `brand`, `kind`) / add dictionary terms |
| PUT/DELETE | `/api/vocabulary/{id}` | edit / delete a term |
| POST | `/api/vocabulary/{id}/variants` | add a known wrong transcription |
| POST | `/api/vocabulary/test` | `{"text": "..."}` → corrected text |
| GET | `/api/vocabulary/hotwords`, `/api/vocabulary/export.yml` | |
| GET/POST | `/api/admin/labels` | list / add labels (`kind`: `intent`, `category`, `subcategory`, `attitude`, `attitude_sub`, `behavior`, `behavior_sub`; `name`, `hypothesis`, `parent_id`) |
| PUT/DELETE | `/api/admin/labels/{id}` | edit / delete one (a category is deleted with its sub-categories) |
| GET | `/api/stats`, `/api/batches`, `/api/labels`, `/api/export.csv` | |

Interactive docs: http://localhost:18600/docs

Bulk import from a script (`API_TOKEN` is the value set in `.env`):
```bash
export API_TOKEN=...
for f in /path/to/calls/*.wav; do curl -H "Authorization: Bearer $API_TOKEN" -F "files=@$f" -F batch_name="Import" http://localhost:18600/api/recordings; done
```

## Data & privacy

- Audio files: `audiodata` volume. Transcripts and analysis: `pgdata` volume.
- Models are only downloaded once (Hugging Face); with `HF_HUB_OFFLINE=1` nothing goes online.
- Access requires a login, see [Authentication](#authentication).

## Possible next steps

- Speaker diarization (agent vs. customer) with pyannote, to analyse only the customer's turns
- Manual correction of labels in the UI, to build a training set
- Fine-tuned intent / category classifier on Thermor data
- Individual accounts, per-user rights or SSO (OIDC)
