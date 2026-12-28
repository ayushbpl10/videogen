# videogen guide

videogen makes a narrated video every day, with AI-written scripts, generated illustrations and a local voice, and publishes it to YouTube and Instagram. It uses free tiers wherever it can and keeps working when one of them runs out. This guide explains how it works, how to set it up, how to run it, and how to fix problems.

## 1. What it does

Every day at the scheduled time the system runs these steps without you:

1. **Pick a topic.** It takes the next unused topic from `topics.yaml`, rotating through categories (for example Ramayana, then Mahabharata). If analytics are available it also picks the best-performing style.
2. **Research and write the script.** An LLM writes the narration using web research (Shorts) or Wikipedia plus your context (long-form). A fact-check pass rewrites any claim the sources do not support.
3. **Narrate.** The local Kokoro voice reads every line. This is free and needs no key.
4. **Make visuals.** One illustration per scene from Cloudflare FLUX, with Kaggle's free GPU as backup. Stock footage and text cards fill any gap.
5. **Render.** Remotion (Shorts) or ffmpeg (long-form) combine voice, visuals, captions and music.
6. **Post-process.** It trims dead air at the start, fixes the pixel format and checks Instagram's requirements.
7. **Write metadata.** Platform-specific titles, captions and hashtags.
8. **Upload.** YouTube and Instagram, when their credentials are set. Failed uploads are retried on the next run without regenerating the video.
9. **Archive and learn.** The video and its metadata are saved in the library. Views and retention are collected later and feed future topic and style choices.

Two formats exist:

| Format | Shape | Length | Where | Engine |
|---|---|---|---|---|
| Short | 9:16, 1080x1920 | 30-60 s | YouTube Shorts, Instagram Reels | OpenReels |
| Long-form | 16:9, 1280x720 | 6-15 min | YouTube | videogen's own pipeline |

A long-form video also queues three Shorts built from its best chapters, linking back to it.

## 2. Quick start

### 2.1 Docker (Linux, macOS, Windows with WSL2)

```bash
git clone https://github.com/ayushbpl10/videogen.git && cd videogen
cp .env.example .env          # then fill in the keys from section 3
docker compose up -d --build  # starts the scheduler and the dashboard
docker compose logs -f        # watch it work
```

The dashboard is at http://localhost:8765.

### 2.2 Native Windows (no Docker)

Run PowerShell as Administrator in the repository folder:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
notepad C:\videogen\.env      # fill in the keys
Start-ScheduledTask videogen  # starts the scheduler (it also starts at boot)
```

Day-to-day commands on Windows use the wrapper: `C:\videogen\run.ps1 <command>`.

### 2.3 Your first video

```bash
python -m videogen run --category ramayana --no-upload    # make one video, do not upload
python -m videogen run                                    # the real daily path, uploads if configured
```

Replace `python -m videogen` with `docker compose run --rm videogen` or `C:\videogen\run.ps1` depending on how you installed it. A Short takes about 7-10 minutes on a small machine, a 3-minute long-form video about 11 minutes.

## 3. Credentials: what you need and where to get it

Only one thing is required to make videos: a text LLM key. Everything else adds capability. Put every key in `.env` (never in `topics.yaml`, never in chat, never in git).

| Purpose | Variables | Where to get it | Free limit |
|---|---|---|---|
| Shorts script (required) | `GOOGLE_API_KEY` | aistudio.google.com, "Get API key" | `gemini-flash-lite-latest` about 500 requests/day |
| Faster, better text | `GROQ_API_KEY` | console.groq.com, API Keys | about 1,000 requests/day |
| Last-resort text backup | `OPENROUTER_API_KEY` | openrouter.ai/keys (pinned to the free Nemotron 3 Ultra) | 20 requests/minute, 50/day (1,000/day after $10 of credits) |
| Illustrations | `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` | Cloudflare dashboard, AI, Workers AI, "Use REST API" | 10,000 neurons/day (about 57 images at 1024x1024) |
| GPU fallback and motion | `KAGGLE_API_TOKEN` | kaggle.com/settings, API Tokens. **Phone-verify the account first.** | about 30 GPU hours/week |
| Stock footage | `PIXABAY_API_KEY` or `PEXELS_API_KEY` | pixabay.com/api/docs, pexels.com/api | free |
| YouTube upload | `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | section 3.1 | free |
| Instagram upload | `IG_USER_ID`, `IG_ACCESS_TOKEN` | section 3.2 | free |

The dashboard's **Providers** tab shows which of these are configured (never the values).

### 3.1 YouTube, step by step

1. In Google Cloud Console create a **new project**. Enable **YouTube Data API v3** (and **YouTube Analytics API** for retention stats).
2. Open **Google Auth Platform**. Set **Branding** (app name, support email, developer email). Under **Audience** set **User type: External**, add your own Google account as a test user, then **Publish app**. If you leave it in Testing, the token expires after 7 days.
3. Create an **OAuth client**. Add `http://localhost:8080/` as an **Authorized redirect URI** (Web application type) or choose **Desktop app** (no URI needed).
4. Put `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` into `.env`.
5. Run `python -m videogen auth-youtube`. It prints a Google link; open it on the machine where the command runs, choose the right **channel**, click **Advanced, Go to ... (unsafe)** if Google warns that the app is unverified, and allow both permissions.
6. Copy the printed `YOUTUBE_REFRESH_TOKEN=...` line into `.env`.
7. Check with `python -m videogen check`. You should see `youtube: OK (<your channel>)`.

Notes: videos from a project that has not passed YouTube's API audit are locked to **private** by YouTube until it does. Custom thumbnails need a phone-verified channel.

### 3.2 Instagram (step by step)

Instagram publishing uses the **Instagram Graph API** with resumable uploads (no public video hosting required):

1. **Switch Instagram to Business or Creator.** In the Instagram app: *Settings → Account type and tools → Switch to professional account* (choose **Creator** or **Business**).
2. **Link to a Facebook Page.** Create a Facebook Page (if you don't have one) and connect your Instagram account to it (*Page Settings → Linked accounts → Instagram*).
3. **Create a Meta App.** Go to [developers.facebook.com](https://developers.facebook.com/) → *My Apps → Create App* → choose **Other** → **Business** → add the **Instagram Graph API** product.
4. **Generate a token with the required permissions.** Open **Tools → Graph API Explorer**, select your Meta App, choose *User Token*, and add permissions:
   - `instagram_basic`
   - `instagram_content_publish`
   - `pages_show_list`
   - `pages_read_engagement`
   Click **Generate Access Token** and approve your Facebook Page + Instagram account.
5. **Find your numeric `IG_USER_ID`.** In Graph API Explorer run:
   - `GET /me/accounts` → copy your Page `id`.
   - `GET /<PAGE_ID>?fields=instagram_business_account` → copy `instagram_business_account.id`. That is your `IG_USER_ID`.
6. **Exchange for a long-lived token (60 days).** In Graph API Explorer click the info icon next to your token → *Open in Access Token Tool* → **Extend Access Token** (or call `/oauth/access_token?grant_type=fb_exchange_token&client_id=...&client_secret=...&fb_exchange_token=<SHORT_TOKEN>`). Put that token in `IG_ACCESS_TOKEN`.
7. **Add to `.env`:**
   ```env
   IG_USER_ID=<numeric_instagram_user_id>
   IG_ACCESS_TOKEN=<long_lived_token>
   # Optional:
   # IG_GRAPH_VERSION=v23.0
   # IG_THUMB_OFFSET_MS=1500
   # IG_TRIAL_STRATEGY=SS_PERFORMANCE
   ```
8. **Verify:** Run `python -m videogen check`. You should see `instagram: OK (<your username>)`.

Notes: `topics.yaml` already includes `instagram` in `defaults.upload` for Shorts (`long` and `cartoon` are YouTube-only). Set `instagram_trial: true` on a category/topic to publish Trial Reels. Long-lived tokens expire after ~60 days, so renew `IG_ACCESS_TOKEN` periodically (or switch to a Meta Business System User token).

## 4. Choosing what gets made: `topics.yaml`

`config/topics.yaml` (on Windows `C:\videogen\topics.yaml`) lists categories and topics. Each option can be set for everything (`defaults`), for a category, or for one topic, and the most specific one wins.

```yaml
defaults:
  visuals: ai
categories:
  ramayana:
    image_style: "epic cinematic illustration inspired by traditional Indian miniature painting"
    topics:
      - Lakshmana chose the forest over the palace
      - topic: Bharata refused the throne and ruled with Rama's sandals
        context: "Start from Bharata finding out about the exile ..."
        format: long
```

The most useful options:

| Option | Values | Meaning |
|---|---|---|
| `visuals` | `ai`, `mixed`, `stock` | `ai` = generated illustrations; `mixed` = some generated, some stock; `stock` = Pexels/Pixabay only |
| `format` | `short`, `long` | 9:16 Short or 16:9 documentary |
| `image_style` | text | art direction added to every image prompt |
| `context` | text | facts and angle you want the script to start from; it is checked against research |
| `voice` | `af_heart`, `am_fenrir`, `bf_emma` ... | Kokoro voice |
| `cta` | `send`, `comment`, `follow`, `none` | how the video ends |
| `upload` | list of `youtube`, `instagram` | where to publish |
| `hashtags` | list | extra tags always added |

Check the rotation any time with `python -m videogen list`.

### 4.1 The cartoon channel (separate pipeline)

Children's cartoons run as their own pipeline: `cartoons.yaml` (moral stories and gentle mythology, 14 stories each), its own
state, its own schedule (default every 2 days at 15:00) and its own YouTube channel.

* **What is different:** a simple script (one small story, a moral), cartoon art direction, a stricter child-safety review,
  a kids disclaimer, Hindi and English versions of every story, and uploads declared **made for kids** (YouTube turns
  comments and personalised ads off for these videos). A cartoon whose illustrations cannot be drawn is retried later, never
  published as text cards.
* **Run it:** `videogen run --pipeline cartoon`, `videogen list --pipeline cartoon`. Held items are released with `videogen release <folder>`.
* **One-time login for the cartoon channel:** put `CARTOON_YOUTUBE_CLIENT_ID` and `CARTOON_YOUTUBE_CLIENT_SECRET` in `.env`, then run
  `videogen auth-youtube --profile cartoon`. Open the printed URL signed in as the channel's owner, approve, copy the address of
  the page that fails to load (`http://localhost/?code=...`) and run `videogen auth-youtube --profile cartoon --code "<address>"`.
  Put the printed `CARTOON_YOUTUBE_REFRESH_TOKEN` in `.env`. The OAuth consent screen must list that Google account as a test
  user, and should be set to "In production" (unverified is fine) or the token expires after 7 days.
* Settings: `CARTOON_ENABLED`, `CARTOON_SCHEDULE_CRON`, `CARTOON_RUN_EVERY_DAYS`; Hindi voice `CARTOON_GEMINI_VOICE` (default Leda) and
  `CARTOON_HINDI_TTS` (default `gemini,elevenlabs`). Videos stay private while `YOUTUBE_PRIVACY=private`.

## 5. Day-to-day use

| Command | What it does |
|---|---|
| `serve` | run the scheduler and the dashboard (the default service) |
| `run` | make one video now (uses the rotation); add `--category`, `--topic`, `--format long`, `--visuals ai`, `--no-upload` |
| `list` | show categories, progress and the next topic |
| `stats` | collect view/retention metrics and show the best-performing styles |
| `check` | test the YouTube and Instagram credentials |
| `auth-youtube` | one-time OAuth to obtain the YouTube refresh token |
| `dashboard` | serve only the dashboard |
| `release` | upload a video that was held for review, after you checked it |
| `refresh-metadata` | upgrade titles, descriptions, hashtags and YouTube tags on old archived and published videos (`--dry-run`, `--local-only`, `--pipeline cartoon`) |
| `verify` | verify all archived videos have YouTube/Instagram uploads and refreshed metadata (`--pipeline cartoon`) |

Where things are saved (`DATA_DIR`, `/data` in Docker, `C:\videogen\data` on Windows):

| Path | Content |
|---|---|
| `library/<date>-<topic>/` | the finished video, `meta.json` (title, caption, hashtags, upload ids), thumbnail and captions for long-form |
| `state.json` | which topics are used, the queue, pending uploads, history |
| `events.jsonl` | every run, upload and failure (the dashboard reads this) |
| `settings.json` | settings changed from the dashboard |
| `genvis_usage.json` | today's Cloudflare neurons and this week's Kaggle hours |
| `runs/` | working files of recent runs (old ones are pruned, `KEEP_RUNS`) |

## 6. The dashboard

Open http://localhost:8765 (or the address you exposed). It refreshes itself every 15 seconds.

| Tab | What you see |
|---|---|
| **Overview** | current stage, next run time, key numbers, videos per day, alerts, the latest videos |
| **Health** | live system health (`/health` and `/api/health?live=1`): all 4 channel authentications, verification gate summary, runtime tools and credential presence |
| **Workflow** | the pipeline diagram; the box for the running stage glows; what each step does and which provider it uses |
| **Work done** | every video with a player and its YouTube link, counts per category, queued Shorts, topic progress, activity log |
| **Performance** | run success rate and durations, uploads per platform, CPU and memory history, child processes, video performance scores, recent errors |
| **Providers** | Cloudflare neurons used today, Kaggle GPU hours left, the LLM fallback order, which credentials are set |
| **Settings** | change non-secret settings (schedule, privacy, visuals, budgets) without editing files |
| **System** | versions, paths, schedule, ffmpeg/node/OpenReels checks, latest log lines |
| **Guide** | this document |

`/api/status` returns the same data as JSON, and `/healthz` returns `ok` for monitoring.

**Settings.** Changes are saved to `settings.json` and used from the next run. Items marked *restart* (schedule, timezone) are read when the scheduler starts. API keys and tokens cannot be edited here.

**Access and security.** By default the dashboard listens on `127.0.0.1` only. To open it from another machine set `DASHBOARD_HOST=0.0.0.0` and a long random `DASHBOARD_TOKEN`; then visit `http://host:8765/?token=<token>` once (it sets a cookie). Without a token anyone who can reach the port can read it, so never expose it without one. Settings can only be changed with JSON requests from the dashboard's own page.

## 7. Visuals, free limits and failover

With `visuals: ai` each scene gets an illustration. The system tries providers in order (`GENVIS_ORDER`, default Cloudflare then Kaggle) and degrades gracefully:

1. **Cloudflare FLUX** produces one image in about 3 seconds. A Short uses about 7 images, a long-form video about 36, so a Short plus a long-form video fits in one day's free allowance. The system tracks the neurons it spends and stops at `CF_DAILY_NEURONS` (default 9,000 of the free 10,000).
2. **Kaggle GPU** takes whatever Cloudflare could not do as one batch (SDXL-Lightning), after a queue wait of a few minutes to half an hour. It also creates up to two short **motion clips** per long-form video (Wan 2.2, experimental). The last `KAGGLE_RESERVE_HOURS` of the weekly quota are never used.
3. **Stock footage** and finally a **text card** fill anything still missing, so a video is always produced.

Shorts use Cloudflare only, because OpenReels asks for one image at a time; scenes beyond the day's budget become stock footage.

## 8. English and Hindi

Every topic can be made in more than one language. Set `languages` per topic, per category or in `defaults`:

```yaml
defaults:
  languages: [en, hi]     # the first one is made now, the others follow the same day
```

- **English** Shorts use OpenReels (Kokoro voice). **Hindi** Shorts use videogen's own renderer: the script is written in Devanagari, narrated by Gemini TTS (free tier, uses `GOOGLE_API_KEY`), illustrated like every other video, and captioned with burned-in Devanagari captions using the bundled Noto Sans Devanagari font.
- The Hindi video is a separate upload with Hindi title, description and tags, and YouTube is told its language. Long-form videos are English only for now.
- Pick the Hindi voice with `GEMINI_TTS_VOICE` (Charon, Orus, Fenrir, Puck, Kore, Leda, Aoede, Sulafat). Gemini TTS has its own small daily quota; when it is used up the video fails and is retried on the next attempt, so keep an eye on the **Providers** tab.
- Try it by hand: `python -m videogen run --category ramayana --language hi --no-upload`, or `--language en,hi` for both.

## 9. Safety review and the disclaimer

Nothing is published without passing a review that is designed to protect religious sentiments:

1. **Rules** catch hateful, mocking, indecent, political or gory wording in English and Hindi.
2. **An AI reviewer** reads the narration, the image ideas, the title and the description. It checks respect, accuracy against the traditional tellings (for example it caught a draft that distorted the Yaksha story), caste or community stereotypes and miracle claims.
3. A flagged line is **rewritten once** and checked again. If it still fails, or the problem is hateful or indecent wording, the video is **held**: it is saved under `library/held/`, nothing is uploaded, and the **Work done** tab and the `list` command show why.
4. After you have looked at a held video yourself, publish it with `python -m videogen release <folder name>`.
5. If the reviewer cannot be reached, the run fails and retries later instead of publishing unreviewed content (`SAFETY_FAIL_OPEN=true` changes that).

**Pictures are checked too.** A vision model (Gemini, with an OpenRouter free model as backup) looks at every generated illustration next to its narration line and the characters' traditional looks, and scores it 0-10. Anything below `IMAGE_MIN_SCORE` (7) is redrawn once using the reviewer's correction; an image that is still wrong (below 4) is dropped and a good neighbouring picture or stock footage is used instead. The **Performance** tab shows how many images were right first time, redrawn and dropped. Redraws use extra free image budget; turn the check off with `IMAGE_CHECK=false`.

Every description and caption also carries a disclaimer (English or Hindi) saying the retelling is AI-assisted, that traditions differ, and that no offence is intended. Characters are drawn from a built-in library of Ramayana, Mahabharata and Puranic figures so that they look the same, and traditional, in every scene. Switch the review off only for experiments (`SAFETY_REVIEW=false`).

## 10. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Run fails with "model is currently experiencing high demand" | Temporary Gemini overload. The run retries with the fallback model and the scheduler retries after 30 minutes. Nothing to do. |
| `youtube: NOT CONFIGURED` | One of the three YouTube values is missing in `.env`. |
| Google error `org_internal` | The consent screen is set to Internal. Change **User type** to External. |
| Google error `access_denied` "has not completed verification" | Add your account under **Audience, Test users**, or publish the app. |
| Google error `redirect_uri_mismatch` | Add `http://localhost:8080/` to the OAuth client's redirect URIs and wait a few minutes. |
| `400 malformed request` when opening the auth link | The long link was cut when copied. Use the link as printed, on one line. |
| YouTube auth stops working after 7 days | The app is still in Testing. Publish it and run `auth-youtube` again. |
| A video is in **Held for review** | The safety review stopped it; read the reason on the **Work done** tab, check the video, then `release` it or delete the folder. |
| Hindi video fails at narration | Gemini TTS quota or `GOOGLE_API_KEY` missing; it retries on the next attempt. |
| Uploaded video is Private | YouTube locks unaudited API projects to private; change it in Studio. |
| Kaggle job fails: "no_internet" | The Kaggle account is not phone-verified. Verify it in Settings; Kaggle is skipped for the rest of that day. |
| Kaggle push returns 400 | The pushed script was too large; keep inputs small (already handled for motion clips). |
| Cloudflare "daily free allocation" error | The 10,000 neurons are used; it resets at 00:00 UTC. The system switches to Kaggle or stock automatically. |
| A Short is mostly text cards | The day's image budget was used up or no generator is configured; check the **Providers** tab. |
| Scheduler not running | Docker: `docker compose ps`. Windows: `Get-ScheduledTask videogen`, then `Start-ScheduledTask videogen`. |
| Dashboard unreachable from another PC | It listens on localhost by default. Set `DASHBOARD_HOST=0.0.0.0` and `DASHBOARD_TOKEN`, and allow the port in the firewall. |
| Low disk space | Lower `KEEP_RUNS`, and delete old folders in `library/` after uploading. |

For anything else, look at the **System** tab log, `events.jsonl` (the **Work done** activity table) and the full log (`docker compose logs` or `C:\videogen\logs\videogen.log`).

## 11. Maintenance and safety

- **Updating.** Docker: `git pull && docker compose up -d --build`. Windows: pull the repository and run `deploy\windows\install.ps1` again; it keeps `.env`, `topics.yaml` and `data`.
- **Backups.** Copy `.env`, `topics.yaml` and `data/state.json` and `data/library`.
- **Rotating keys.** Replace the value in `.env` and restart the service. Rotate any key that was ever pasted into a chat or ticket.
- **Content.** Narration is AI-generated and fact-checked against sources, but you are responsible for what is published. Review the first videos, especially names and religious or historical details. YouTube's AI disclosure label is on by default (`YOUTUBE_SYNTHETIC_DISCLOSURE`). Keep `image_style` respectful for sacred subjects.
- **Terms.** Pixabay and Pexels footage is credited in descriptions. Free tiers can change; re-check limits occasionally.

## 12. For developers

| Path | Role |
|---|---|
| `videogen/cli.py` | commands and the scheduler |
| `videogen/pipeline.py` | one run: pick, generate, metadata, archive, upload, retry |
| `videogen/generate.py` | drives OpenReels for Shorts |
| `videogen/longform/` | long-form pipeline |
| `videogen/genvis/` | image/motion providers, failover, budgets and the local image gateway |
| `videogen/uploaders/` | YouTube and Instagram |
| `videogen/dashboard.py`, `settings.py`, `events.py`, `status.py` | the dashboard and its data |

Run the tests with coverage in Docker (it has ffmpeg): `docker run --rm -v "$PWD":/src -w /src -e PYTHONPATH=/src --entrypoint sh videogen:latest -c "pip install pytest pytest-cov psutil && python -m pytest --cov=videogen --cov-report=term-missing"`.
