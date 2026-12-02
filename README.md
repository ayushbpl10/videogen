# videogen

Daily, fully automated short-video channel in one Docker container:

```
topics.yaml (topic + context)  ->  OpenReels: web research -> script -> free TTS -> free stock footage
-> captions + music -> 1080x1920 MP4  ->  YouTube Shorts + Instagram Reels
```

Video generation is done by the MIT-licensed [OpenReels](https://github.com/tsensei/OpenReels) (pinned in the
`Dockerfile`). This repo adds the topics file, per-category options, daily scheduler, metadata (title /
description / hashtags) and the YouTube + Instagram uploaders.

## Everything free

| Need | Free tool | Key |
|---|---|---|
| Research + script LLM | Google Gemini free tier (built-in web search) **or** local Ollama (+ Tavily free search) | `GOOGLE_API_KEY` (free) |
| Voice | Kokoro-82M local TTS (model downloads on first run) | none |
| Visuals | Pexels / Pixabay stock footage | `PEXELS_API_KEY` / `PIXABAY_API_KEY` (free) |
| Music | OpenReels bundled royalty-free library | none |
| Render | Remotion + FFmpeg (in container) | none |
| Scheduling | APScheduler cron inside the container | none |

AI image/video generation is optional and not free; the default `visuals: stock` never calls it.

## Quick start

```bash
git clone https://github.com/ayushbpl10/videogen.git && cd videogen
cp .env.example .env            # fill in keys (see below)
$EDITOR config/topics.yaml      # your topics + context
docker compose build

# 1. generate one video without uploading, to check quality (output in the `videogen-data` volume)
docker compose run --rm videogen run --category space --no-upload

# 2. verify upload credentials
docker compose run --rm videogen check

# 3. start the daily scheduler
docker compose up -d
```

Handy commands (all via `docker compose run --rm videogen ...`):

| Command | What it does |
|---|---|
| `serve` | scheduler (container default); `RUN_ON_START=true` also fires one run at start |
| `run` | generate + upload one video now. Flags below |
| `list` | categories, how many topics used, and what is next |
| `check` | validates YouTube / Instagram credentials |
| `stats` | collects metrics for videos older than 48h and shows scores + best-performing styles |
| `auth-youtube` | one-time OAuth to get `YOUTUBE_REFRESH_TOKEN` |

Every finished video is archived permanently in the data volume under `library/<date>-<time>-<topic>/` (`short.mp4` or `long.mp4`, `thumbnail.jpg`/`captions.srt` for long-form, and `meta.json` with title, description, Instagram caption, hashtags and upload status). Without upload credentials videos are simply saved there. Copy them out with `docker compose cp videogen:/data/library ./library`. Working folders in `runs/` are pruned to the last `KEEP_RUNS` (default 7); `library/` is never pruned, so watch disk space (a Short is a few MB, a long video roughly 30-100 MB at 720p).

## Generated visuals on free remote GPUs (`visuals: ai | mixed`)

Stock footage can only be symbolic. With `visuals: ai` every scene gets an illustration written from the narration, in
the category's `image_style`, animated with a slow Ken Burns zoom/pan. No GPU is needed on the host:

| Provider | Free allowance | Used for |
|---|---|---|
| Cloudflare Workers AI (FLUX.1 schnell, Apache-2.0) | 10,000 neurons/day, about 57 images at 1024x1024 | per-image, synchronous: Shorts and long-form |
| Kaggle notebook GPU (SDXL-Lightning images, Wan 2.2 5B motion) | about 30 GPU-hours/week | batch fallback for stills; 2 motion "hero" clips per long video |

**Failover.** Long-form tries providers in `GENVIS_ORDER` (default Cloudflare, then Kaggle): whatever Cloudflare cannot
produce today is handed to Kaggle as one batch, and any shot neither can produce falls back to stock footage, then to a
text card. Kaggle jobs wait in a queue and load models for minutes, so they only suit batches. OpenReels (Shorts) asks for
one image at a time, so Shorts use Cloudflare through a local OpenAI-compatible gateway; Shorts plan their generated
scenes against today's remaining neuron budget and the rest become stock footage. Spend is tracked in
`genvis_usage.json`; Kaggle's own `kaggle quota` is checked too and the last `KAGGLE_RESERVE_HOURS` are never used.

Credentials never reach the OpenReels/Node subprocesses (`CLOUDFLARE_*` and `KAGGLE_*` are stripped). Motion clips use
Wan 2.2 on a free T4/P100 and are experimental: if one fails or is too slow the shot keeps its Ken Burns still.
Generated images of deities are stylised illustrations; keep `image_style` respectful and review the first videos.

## Windows host without Docker (native install)

Linux containers need WSL2/Hyper-V, which many Windows VMs cannot run (no nested virtualization). For those hosts
`deploy/windows/install.ps1` installs the same stack natively (Node 22, ffmpeg, pinned OpenReels with two small
Windows patches, Python venv) under `C:\videogen` and registers a startup scheduled task named `videogen`:

```powershell
# elevated PowerShell, needs Node 22+, git, Python 3.10+ on PATH
.\deploy\windows\install.ps1
notepad C:\videogen\.env          # keys (file is ACL-restricted to Administrators/SYSTEM)
notepad C:\videogen\topics.yaml   # topics + context
powershell -File C:\videogen\run.ps1 run --category space --no-upload   # test one video
powershell -File C:\videogen\run.ps1 check                                # verify upload creds
Start-ScheduledTask videogen                                              # start the daily scheduler
```

Logs: `C:\videogen\logs\videogen.log`; finished videos: `C:\videogen\data\library`. Re-running the installer upgrades
in place and keeps `.env` and `topics.yaml`. `run.ps1` accepts every command and flag documented here.

## Topics file and per-category options

`config/topics.yaml` (mounted read-only; edit and `docker compose restart videogen`). Each day the next category
(round-robin) provides its next unused topic; when a category runs out it starts over. `context` is handed to
the researcher as the angle/starting facts, and is verified against web research.

Every option can be set per topic, per category, in `defaults`, or at start time with `run` flags
(precedence: flags > topic > category > defaults):

| Option / flag | Values |
|---|---|
| `platform` / `--platform` | `youtube`, `instagram`, `tiktok` (duration targets) |
| `visuals` / `--visuals` | `stock` (free, default), `mixed`, `ai` (last two need `IMAGE_PROVIDER` key) |
| `archetype` / `--archetype` | any of OpenReels' 14 styles (e.g. `cinematic_documentary`, `infographic`) |
| `pacing` / `--pacing` | `fast`, `moderate`, `cinematic` |
| `voice` / `--voice` | Kokoro voice (`af_heart`, `bm_george`, ...) |
| `music` / `--no-music` | `true` / `false` |
| `upload` / `--upload` | `[youtube, instagram]` |
| `direction` / `--direction` | free-text creative brief |
| `cta` | `send` (default), `comment`, `follow`, `none`: how the last scene ends |
| `instagram_trial` | `true` publishes a Trial Reel (non-followers first, auto-graduates if it performs) |

`archetype`, `voice` and `pacing` may be lists. Videos rotate through the list (or, once enough analytics exist, favour
the best performer with 25% exploration), so the channel does not look templated.

Ad-hoc: `docker compose run --rm videogen run --topic "How vaccines train the immune system" --category tech --visuals stock --pacing fast`.

> Format note: OpenReels renders vertical 1080x1920 only (the right format for Shorts and Reels). Landscape 16:9
> is not supported by the upstream renderer.

## Built for retention (what the system does and why)

Grounded in YouTube's and Instagram's public guidance (YouTube: appeal / engagement / satisfaction, the opening seconds decide;
Instagram: watch time, likes per reach and, for non-followers, sends per reach):

* **Hook-first scripts**: every brief tells the director to open on the result/problem (no greeting or title card,
  first sentence under 10 words), plant a second curiosity beat by about 7s, and change visuals every ~3s.
* **Send-oriented ending** (`cta: send`): "send this to someone who..." because sends drive Instagram reach to non-followers.
* **Dead-air trim**: silence before the first spoken word is trimmed (only when 0.35s or more, max 0.8s).
* **Instagram-ready file**: H.264/yuv420p/AAC, moov atom first (`+faststart`), validated against Meta's Reel spec
  (duration 3s-15min, 300MB, 23-60fps) before upload. Cover frame via `IG_THUMB_OFFSET_MS`.
* **Stock relevance check** (vision model) is opt-in (`STOCK_VERIFY=true`): it costs about one LLM call per scene, which
  the Gemini free tier cannot afford (`gemini-2.5-flash` allows ~20 requests/day). When enabled it uses a light model.
* **Fact-check**: after the director writes a Short (and after each long-form chapter) an LLM pass compares every narration
  line with the topic's context/sources and rewrites claims that are unsupported or contradict them (for example it
  fixed an invented "Hanuman lifted the mountain to save the sun" in testing). `FACT_CHECK=false` disables it.
* **Free-tier resilience**: OpenReels runs on `gemini-flash-lite-latest` by default (free tier about 500 requests/day);
  if a run fails it is retried once with `LLM_FALLBACK_MODEL` (default `gemini-2.5-flash`, which only allows about
  20/day but writes slightly better). Our own calls go Groq first, then Gemini light, and switch backend immediately
  on a daily-quota error.
* **Per-platform copy**: short YouTube title with the hook, a different first line for Instagram.
* **Feedback loop**: `stats` / a 12-hourly job collect Instagram Insights (views, reach, shares, average watch time,
  3-second skip rate) and YouTube Analytics (average view %, engaged views, shares). Each video gets a documented 0-1
  score (60% retention, 40% share rate, minus skip rate) used to choose among list-valued options
  (`LEARN_FROM_ANALYTICS=false` disables). Enable the **YouTube Analytics API** in your Google Cloud project; without it
  only public counters are used. "Stayed to watch" is not available through the API.

These are practitioner-consensus tactics, not guarantees: neither platform publishes ranking weights.

## Credentials

Everything is passed as environment variables (`.env`, never committed).

### Which LLM does what
| Task | Model |
|---|---|
| Shorts research, director, critic (inside OpenReels) | Gemini `gemini-flash-lite-latest` (`LLM_MODEL`), retried once with `gemini-2.5-flash` |
| Long-form outline and chapters, titles/captions, stock-search queries, fact-check | Groq `openai/gpt-oss-120b` first (`GROQ_API_KEY`), then Gemini light, then Gemini |

OpenReels cannot use Groq: its director needs schema-enforced JSON, and Groq's gpt-oss rejects the generated object
("Failed to validate JSON") even with structured outputs on. Groq is therefore used only where this repo makes the call.
Groq's free tier (about 1000 requests/day and 8000 tokens/minute on gpt-oss-120b) is paced automatically via `Retry-After`.

### Gemini (LLM + research) and Pexels (footage)
* `GOOGLE_API_KEY`: https://aistudio.google.com/apikey (free tier; rate-limited, a daily video fits comfortably).
* `PEXELS_API_KEY`: https://www.pexels.com/api/ (optionally `PIXABAY_API_KEY`).
* Fully offline LLM instead: `docker compose --profile ollama up -d`, `docker compose exec ollama ollama pull llama3.1:8b`,
  then set `LLM_PROVIDER=openai-compatible`, `LLM_BASE_URL=http://ollama:11434/v1`, `LLM_MODEL=llama3.1:8b`, and a free
  `TAVILY_API_KEY` with `SEARCH_PROVIDER=tavily` for web research. CPU-only Ollama is slow and the script quality is lower.

### YouTube
1. Google Cloud Console -> new project -> enable **YouTube Data API v3**.
2. OAuth consent screen: add yourself as a user, then **publish the app ("In production")**. In "Testing" mode refresh
   tokens expire after 7 days.
3. Credentials -> OAuth client ID -> **Desktop app**. Put the ID/secret in `.env` as `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET`.
4. `docker compose run --rm -p 127.0.0.1:8080:8080 videogen auth-youtube`, open the printed URL, approve, and copy the printed
   `YOUTUBE_REFRESH_TOKEN` into `.env`.
5. Important: videos uploaded through API projects that have not passed YouTube's
   [API compliance audit](https://support.google.com/youtube/contact/yt_api_form) are locked to **private**. Either submit the audit form, or
   keep the default and publish manually, or accept private uploads. Quota is 10,000 units/day and an upload costs 1,600.

### Instagram Reels (Instagram Graph API)
Requires an Instagram **Business/Creator** account linked to a Facebook Page.
1. https://developers.facebook.com -> create an app (Business type) with the Instagram Graph API / Facebook Login for Business.
2. Generate a **Page access token** with `instagram_basic`, `instagram_content_publish`, `pages_read_engagement` (use a
   long-lived user token to derive the Page token, which then does not expire).
3. `IG_USER_ID` is the Instagram business account ID (`GET /{page-id}?fields=instagram_business_account`); `IG_ACCESS_TOKEN` is that token.
4. For your own account the app can stay in Development mode (you are an app admin/tester); no app review is needed.

Upload uses Meta's resumable upload, so no public hosting of the video is needed. Instagram caps API publishing at
100 posts / 24h (irrelevant for one a day).

## Long-form videos (16:9, 6-15 min, YouTube)

Set `format: long` on a topic or category (or `run --format long`). Pipeline: owner `context` + Wikipedia as the only
sources -> outline (3 title options, thumbnail text, promise) -> cold open, chapters that each end on an open loop, payoff
-> fact check that drops any line whose figures (years, numbers above 10) are not in the sources -> Kokoro narration ->
Pexels/Pixabay landscape footage -> ffmpeg render with ducked music and chapter title cards -> 1280x720 thumbnail,
chapter timestamps in the description, SRT. Each long video also queues 3 Shorts built from its best chapters, which link
back to it. Tune with `LONGFORM_*` in `.env`. Measured on 4 vCPUs without GPU (synthetic footage, so excluding Pexels download time): about 3x real time at 1920x1080 (3.2 min video in 10 min) and about 1.6x real time at 1280x720, so a 10-minute video needs roughly 15-30 minutes. Use `LONGFORM_RES=1280x720` on slow hosts. Captions upload is opt-in
(`YOUTUBE_CAPTIONS=true`, needs the broad `youtube.force-ssl` scope and a fresh `auth-youtube`).

## Security notes

* Secrets only come from environment variables / `.env` (git- and docker-ignored); nothing is written to disk by the app.
  The Windows installer restricts `.env` to Administrators and SYSTEM.
* Upload credentials (`YOUTUBE_*`, `IG_*`) are stripped from the environment of the OpenReels / Node subprocesses.
* Instagram tokens are sent in the `Authorization` header (never in URLs) and are redacted from error messages.
* YouTube scopes are minimal (`upload`, `readonly`); the broad `force-ssl` scope is opt-in.
* OpenReels is pinned to a commit, pnpm to a version with a frozen lockfile; the Windows installer verifies the ffmpeg SHA-256.
* The one-time `auth-youtube` listener should be published on loopback only (`-p 127.0.0.1:8080:8080`).
* Known residual risks: the container runs as root (Chrome/Remotion), the base image is tagged not digest-pinned, Python
  dependencies use version ranges, and the Windows task runs as SYSTEM. Harden these for a shared host.

## Reliability

* A failed run is retried (`MAX_RETRIES`, `RETRY_DELAY_MINUTES`).
* If the video rendered but one platform's upload failed, only that upload is retried; the video is not regenerated and the topic
  is not skipped or duplicated.
* State (`state.json`, rendered videos) lives in the `/data` volume.

## Develop

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
```

## Content notes

Generated media is AI-assisted. YouTube uploads are flagged as synthetic content by default
(`YOUTUBE_SYNTHETIC_DISCLOSURE`). Stock clips come from Pexels/Pixabay under their licenses; check their terms for
monetised channels. Mass-produced, low-effort content can be demonetised by YouTube's "inauthentic content" policy, so use
specific topics and real context in `topics.yaml`.
