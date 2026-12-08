---
name: videogen
description: Guide and operational skill for the videogen autonomous video studio (architecture, dual-channel pipelines, testing with 100% coverage, deployment to Windows VM, failure diagnosis, and credentials).
allowed-tools:
  - read
  - grep
  - glob
  - exec
---

# Videogen Autonomous Video Studio Skill

This skill documents the complete architecture, operational workflows, testing requirements, deployment procedures, and troubleshooting guidelines for the `videogen` autonomous video studio.

---

## 1. Project Overview & Architecture

`videogen` is an autonomous, cloud-orchestrated video generation studio that researches topics, writes vetted scripts, synthesizes broadcast-quality audio, generates AI illustrations/videos, renders finished vertical Shorts and 16:9 widescreen documentaries/storybooks, and publishes them automatically to YouTube.

### Core Repositories & Environments
- **Local Source Repository:** `/root/repos/videogen`
- **GitHub Upstream:** `ayushbpl10/videogen` (branch `main`)
- **Encrypted Credentials Vault:** `https://github.com/ayushbpl10/videogen_creds.git` (AES-256 encrypted using user passphrase)
- **Production Windows VM:** `C:\videogen` (Windows Server 2022, 4 vCPUs, 8 GB RAM, no GPU)
- **Dashboard Web UI:** `http://10.227.225.255:8765/?token=<DASHBOARD_TOKEN>`

---

## 2. Dual-Channel Pipeline Architecture

The studio operates two completely distinct, isolated channels with independent topic rotation, states, audience declarations, and YouTube OAuth credentials:

| Feature | Main Channel (`graphic designer`) | Cartoon Channel (`Meme Gyaan`) |
|---|---|---|
| **Content Focus** | Hindu mythological epics (Ramayana, Mahabharata, Puranas) | Children's moral fables (Panchatantra, Jataka, Akbar-Birbal) and gentle mythology |
| **Topics Config** | `config/topics.yaml` (VM: `C:\videogen\topics.yaml`) | `config/cartoons.yaml` (VM: `C:\videogen\cartoons.yaml`) |
| **State File** | `data/state.json` | `data/state_cartoon.json` |
| **Supported Formats** | Both **Shorts** (9:16 vertical, ~45s) and **Long** (16:9 widescreen documentary, ~6–15m) | Both **Shorts** (9:16 vertical) and **Long** (16:9 storybook with chapters) |
| **Languages** | Hindi (`hi`, default) and English (`en`) | Hindi (`hi`, default) and English (`en`) |
| **YouTube Audience** | `selfDeclaredMadeForKids: false` | `selfDeclaredMadeForKids: true` (COPPA compliant) |
| **YouTube OAuth** | `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | `CARTOON_YOUTUBE_CLIENT_ID`, `CARTOON_YOUTUBE_CLIENT_SECRET`, `CARTOON_YOUTUBE_REFRESH_TOKEN` |
| **Schedule** | Daily at 09:00 UTC (`SCHEDULE_CRON=0 9 * * *`) | Daily at 15:00 UTC (`CARTOON_SCHEDULE_CRON=0 15 * * *`) |
| **CLI Switch** | `videogen run` | `videogen run --pipeline cartoon` |

---

## 3. Directory & File Reference

```
videogen/
├── __init__.py
├── __main__.py               # CLI entrypoint
├── cli.py                    # Command-line interface and subcommands
├── pipeline.py               # Main pipeline runner, state transitions, upload retry engine
├── generate.py               # OpenReels / native pipeline dispatch
├── nativeshort.py            # Vertical Shorts renderer (audio mastering, Ken Burns, burned-in ASS captions)
├── characters.py             # 57 canon characters, Hindu iconography rules, Devanagari proofreading engine
├── safety.py                 # Deterministic regex + LLM safety review gate & rewrite engine
├── factcheck.py              # LLM-based fact-checking pass against canonical traditions
├── metadata.py               # Multilingual upload metadata generator (YouTube titles, descriptions, hashtags)
├── failures.py               # Structured post-mortem failure diagnostics and JSON persistence
├── dashboard.py              # Product-grade web dashboard (sidebar layout, live workflow, manual run buttons)
├── settings.py               # Editable runtime settings with type validation and defaults
├── status.py                 # Live stage tracker with dead-PID recovery
├── events.py                 # Append-only JSONL event stream (events.jsonl)
├── edge_tts_provider.py      # Microsoft Edge Neural TTS provider (Madhur, Swara, Prabhat voices)
├── elevenlabs_tts.py         # ElevenLabs multilingual v2 narration with free-tier attribution
├── gemini_tts.py             # Google Gemini text-to-speech engine (Charon, Leda, Puck voices)
├── disclaimer.py             # Standard religious & children's disclaimers in English & Hindi
├── archetypes.py             # Narrative archetypes (dharma_sankat, shaap_vardaan, veer_gatha, rahasya_bodh)
├── postprocess.py            # FFmpeg compliance checks and video probing
├── secure.py                 # Environment sanitization and secret redactor
├── genvis/
│   ├── chain.py              # Multi-provider visual failover chain (Cloudflare -> Pollinations -> Nereo -> Kaggle)
│   ├── cloudflare.py         # Cloudflare Workers AI FLUX.1 schnell client with multi-account rotation
│   ├── pollinations.py       # Keyless Pollinations (Turbo/FLUX) generator with HTTP 402/429 handling
│   ├── nereo.py              # Nereo pay-as-you-go visual failover (Z-Image / FLUX Klein)
│   ├── hf_video.py           # Hugging Face ZeroGPU (LTX-Video 2B) cloud animation
│   ├── kaggle_gpu.py         # Headless Kaggle Tesla T4 GPU kernel runner for SDXL & LTX-Video
│   ├── gateway.py            # Local OpenAI-compatible image gateway for OpenReels
│   └── usage.py              # Rolling usage tracking and exhaustion tracker (genvis_usage.json)
├── longform/
│   ├── __init__.py           # Long-form 16:9 orchestrator, chapter planning, shorts derivation
│   ├── script.py             # Multi-chapter documentary and storybook scriptwriter
│   ├── render.py             # 16:9 video assembly, chapters, voice EQ, sidechain ducking, thumbnail
│   ├── cards.py              # Pillow card renderer (chapter cards, fallback shots, thumbnails)
│   ├── voice.py              # Narration synthesis (Kokoro on CPU or Hindi TTS failover)
│   ├── footage.py            # Stock video search and caching (Pexels / Pixabay)
│   └── research.py           # Web research gatherer
```

---

## 4. Key Engineering Standards & Guard-Rails

### 100% Statement Coverage Mandate
CI enforces `fail_under = 100` in `pyproject.toml`. Any modification must include comprehensive unit/integration tests covering all branches:
```bash
docker run --rm -v /root/repos/videogen:/src -w /src -e PYTHONPATH=/src --entrypoint sh videogen:latest -c \
  'pip install -q pytest pytest-cov psutil edge-tts && python -m pytest -q -p no:cacheprovider --cov=videogen --cov-report=term-missing'
```

### Devanagari Proofreading & Strict Iconography
- **Iconography Rule (`characters.py`):** Rama, Lakshmana, Krishna, Bharata, and Arjuna must **always** be depicted as youthful, radiant, and clean-shaven (**NEVER old, NO beard, NO moustache, NO grey hair**). Hanuman must have monkey features and fur (never a plain human).
- **Proper Nouns Engine (`characters.proofread_devanagari`):** Automatically corrects typos using Unicode boundary patterns `(?<![ऀ-ॿ])(?:...)(?![ऀ-ॿ])`. Corrects `अशोक` (never `अषोक`), `सीता` (never `सिता`), `लक्ष्मण` (never `लछमन`), `विभीषण`, `कुंभकर्ण`, `द्रौपदी`, `भीष्म`, `चक्रव्यूह`, etc.

### Channel Isolation Guard
In `pipeline.py`, YouTube channel profile is hard-locked to `job.kind`:
- `kind == "cartoon"` $\implies$ uploads strictly to `CARTOON_YOUTUBE_*` (`Meme Gyaan`) with `made_for_kids=True`.
- `kind != "cartoon"` $\implies$ uploads strictly to `YOUTUBE_*` (`graphic designer`) with `made_for_kids=False`.

---

## 5. Deployment to Windows VM

The Windows VM runs at IP `10.227.225.255`. Deployment is executed via WinRM:

### Deploy Steps
1. Verify 100% coverage locally in Docker.
2. Commit and push to GitHub `main` branch.
3. Trigger remote deploy script via WinRM:
   ```bash
   cat <<'EOF' | WU=Administrator WP="$VM_PASSWORD" WT=60 timeout 120 /tmp/vgvenv/bin/python /tmp/winrm_run.py
   Remove-Item C:\videogen-deploy2.log -ErrorAction SilentlyContinue
   Start-Process powershell -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','C:\videogen-deploy2.ps1' -RedirectStandardOutput C:\videogen-deploy2.out -RedirectStandardError C:\videogen-deploy2.err -WindowStyle Hidden
   EOF
   ```
4. Wait ~180s for git clone, dependency sync, and backup creation, then verify completion in `C:\videogen-deploy2.log`.
5. Restart the scheduled task:
   ```bash
   cat <<'EOF' | WU=Administrator WP="$VM_PASSWORD" WT=30 timeout 40 /tmp/vgvenv/bin/python /tmp/winrm_run.py
   Start-ScheduledTask videogen; Start-Sleep 10
   (Get-ScheduledTask videogen).State
   EOF
   ```

### Config Preservation on VM
The deploy script `C:\videogen-deploy2.ps1` automatically backs up `.env`, `topics.yaml`, `cartoons.yaml`, and state files into `C:\videogen\backup\<timestamp>\` before updating application code.

---

## 6. Common CLI Commands

All commands can be run on Linux or on the Windows VM via `run.ps1`:

- **Run next video now:**
  ```bash
  videogen run
  videogen run --pipeline cartoon
  ```
- **Continuous generation until daily quotas exhausted:**
  ```bash
  videogen run --until-exhausted
  videogen run --pipeline cartoon --until-exhausted
  ```
- **List categories and upcoming topic:**
  ```bash
  videogen list
  videogen list --pipeline cartoon
  ```
- **Retry any unuploaded or failed videos in library:**
  ```bash
  videogen retry-uploads
  videogen retry-uploads --pipeline cartoon
  ```
- **List and inspect failure diagnostic logs:**
  ```bash
  videogen failures
  videogen failures <failure_id_or_file>
  ```
- **Release a video held by the safety gate:**
  ```bash
  videogen release <folder_name_under_library_held>
  ```
- **One-time YouTube OAuth authorization:**
  ```bash
  videogen auth-youtube                          # main channel
  videogen auth-youtube --profile cartoon        # cartoon channel
  ```

---

## 7. Troubleshooting & Recovery

1. **Stale Stage / Pipeline Busy:**
   `status.read()` checks `_is_alive(pid)` to recover from crashed or killed processes. To force reset manually on the VM:
   ```powershell
   & C:\videogen\venv\Scripts\python.exe -c "from videogen import status; status.idle()"
   ```
2. **Missing Uploads in Library:**
   Run `videogen retry-uploads` (or `videogen retry-uploads --pipeline cartoon`). It automatically scans `library/`, reconstructs metadata, proofreads titles, and uploads to the appropriate YouTube channel.
3. **Cloudflare Neuron Quota:**
   Cloudflare Workers AI uses multi-account rotation (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_ACCOUNT_ID_2`). To add more free capacity, create another free Cloudflare account and add `CLOUDFLARE_ACCOUNT_ID_3` and `CLOUDFLARE_API_TOKEN_3` to `C:\videogen\.env`.
4. **Failure Logs Inspection:**
   Check `DATA_DIR/failures/` on the VM or view them in the dashboard under the **Performance** tab. Run `videogen failures <id>` for the complete stack trace and system memory/disk snapshot.
