"""Native vertical Shorts for languages OpenReels cannot do (Hindi): script -> fact-check -> safety review -> narration
(Gemini TTS) -> generated illustrations with Ken Burns motion -> burned-in Devanagari captions (libass + bundled Noto
Sans Devanagari) -> music mix. Returns the same Result shape as generate.generate_video so the pipeline is unchanged."""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from . import archetypes, characters, edge_tts_provider, elevenlabs_tts, factcheck, gemini_tts, postprocess, safety, status
from . import metadata as md
from .genvis import ProviderExhausted, chain
from .longform import cards, render as lf_render
from .longform import research, voice as lf_voice
from .longform import script as script_mod
from .longform.script import MOODS, Line

log = logging.getLogger("videogen.nativeshort")
FONT_DIR = Path(__file__).with_name("assets") / "fonts"
FONT_NAME = "Noto Sans Devanagari"
W, H, FPS = 1080, 1920, 30
LANGUAGES = {
    "hi": ("Hindi", "Devanagari script only (write names such as राम, कृष्ण, हनुमान, कर्ण in Devanagari; no English words)"),
    "en": ("English", "plain, vivid English"),
}
SCRIPT_PROMPT = """You write the narration of a 45-55 second vertical Short about a story from the Hindu epics, in {language}: {script_note}.
Topic: {topic}
Facts and angle to start from (verify nothing beyond these and well-known tradition):
{sources}
{cast}
{arch_guide}
Rules:
- {n} lines. Each line is ONE short spoken sentence of 8-14 words.
- Line 1 is the hook: a bold, true claim or a question in at most 10 words. No greeting, no "did you know".
- Plant a second curiosity beat by line 3. The last line is a send-prompt in the same language ("send this to someone who ...").
- Respectful, devotional tone; honorifics for deities and sages; say "according to the Valmiki Ramayana / Vyasa's Mahabharata" when traditions differ; never invent events; no mockery, no politics, no comparing religions.
- image_prompt: ONE vivid English sentence describing the illustration for that line (setting, subject, action, light), naming the characters explicitly. No text inside the image.
Reply with JSON only: {{"music_mood": "<one of: {moods}>", "lines": [{{"text": "one sentence in {language}", "image_prompt": "illustration in English"}}]}}"""


CARTOON_PROMPT = """You write the narration of a 40-50 second vertical cartoon Short for children aged 3-9, in {language}: {script_note}.
Topic: {topic}
Story material to start from (keep it faithful, nothing beyond this and the well-known telling):
{sources}
{cast}
Rules:
- {n} lines. Each line is ONE short, simple spoken sentence of 6-12 words, easy for a child to follow.
- Line 1 is a friendly hook: a playful question or a surprising little moment, at most 10 words. No greeting.
- Tell ONE small story with a clear beginning, a funny or exciting middle and a happy ending. Use cheerful, warm, playful words; sound effects like "hmm" or "wow" are welcome.
- The second last line states the moral or lesson in one gentle sentence. The last line is a loving closing in the same language ("share this story with a friend").
- Completely child-safe: no violence beyond a gentle cartoon level, no death, blood, weapons used on anyone, scary or frightening scenes, romance, politics, religion-versus-religion talk, alcohol or any adult theme. If the tradition has a scary part, soften it or leave it out.
- Mythology stories stay faithful to the tradition and respectful to the deities, told like a loving grandparent would; never invent events or make the divine figures silly.
- image_prompt: ONE vivid English sentence describing the cartoon illustration for that line (setting, named characters, simple action, bright light). Same character design every time. No text inside the image.
Reply with JSON only: {{"music_mood": "<one of: {moods}>", "lines": [{{"text": "one sentence in {language}", "image_prompt": "cartoon illustration in English"}}]}}"""
KIDS_TTS_STYLE = "Narrate in {language} in a cheerful, warm, playful storyteller voice for young children, at a natural, unhurried pace: "


def write_script(job, sources) -> tuple[list[Line], str]:
    """The narration lines (with image ideas) and a music mood. Retries the LLM up to 3 times on unusable replies."""
    language, note = LANGUAGES[job.language]
    cast = characters.cast_guide(f"{job.topic} {job.context}")
    if job.kind == "cartoon":
        prompt = CARTOON_PROMPT.format(language=language, script_note=note, topic=job.topic, n="8-10", moods=", ".join(MOODS),
                                       sources=(sources.text[:6000] or "(none: rely on the well-known telling)"),
                                       cast=f"\n{cast}\n" if cast else "")
        return _script_from(prompt)
    arch = archetypes.EPIC_ARCHETYPES.get(getattr(job, "archetype", None) or "") or archetypes.detect_archetype(job.topic, job.context)
    arch_guide = archetypes.prompt_guidance(arch, job.language)
    prompt = SCRIPT_PROMPT.format(language=language, script_note=note, topic=job.topic, n="7-9", moods=", ".join(MOODS),
                                  sources=(sources.text[:6000] or "(none: rely on the well-known traditional telling)"),
                                  cast=f"\n{cast}\n" if cast else "", arch_guide=arch_guide)
    return _script_from(prompt)


def _script_from(prompt: str) -> tuple[list[Line], str]:
    for attempt in range(3):
        try:
            data = md.extract_json(md.chat(prompt, temperature=0.6))
            lines = script_mod._lines(data)
            if not 5 <= len(lines) <= 12:
                raise ValueError(f"{len(lines)} lines")
            for ln in lines:
                ln.text = characters.proofread_devanagari(ln.text)
            mood = data.get("music_mood")
            return lines, mood if mood in MOODS else MOODS[0]
        except Exception as e:
            log.warning("short script attempt %d failed: %s", attempt + 1, e)
    raise RuntimeError("could not write the short script")


def ass_time(t: float) -> str:
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def chunks(text: str, max_words: int = 4) -> list[str]:
    words = text.split()
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)] or [""]


def write_ass(segments: list[tuple[float, float, str]], path: Path) -> Path:
    """Burned-in captions: each line is split into short chunks shown in turn, timed by their share of the line."""
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,"
            "StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            f"Style: Default,{FONT_NAME},96,&H00FFFFFF,&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,400,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    events = []
    for start, dur, text in segments:
        parts = chunks(text.replace("{", "(").replace("}", ")").replace("\n", " "))
        total, t = sum(len(p) for p in parts) or 1, start
        for p in parts:
            d = dur * len(p) / total
            events.append(f"Dialogue: 0,{ass_time(t)},{ass_time(t + d)},Default,,0,0,0,,{p}")
            t += d
    path.write_text(head + "\n".join(events) + "\n", encoding="utf-8")
    return path


def _fpath(p: Path) -> str:
    """A path safe inside an ffmpeg filter argument (forward slashes, escaped drive colon)."""
    return str(p).replace("\\", "/").replace(":", r"\:")


def _tts(language: str, texts: list[str], voice: str, out_dir: Path, kids: bool = False) -> tuple[list[Path], str]:
    """Narration and the name of the provider that made it. Hindi tries HINDI_TTS in order (default ElevenLabs, then
    Gemini); a provider that is not configured, out of credits or failing is skipped. Children's cartoons prefer Gemini
    (a playful voice and no ElevenLabs credit line in the title): CARTOON_HINDI_TTS."""
    if language != "hi":
        return lf_voice.synthesize(texts, voice, out_dir), "kokoro"
    gemini = gemini_tts.synthesize
    if kids:
        def gemini(t, v, o):
            return gemini_tts.synthesize(t, os.getenv("CARTOON_GEMINI_VOICE", "Leda"), o, style=KIDS_TTS_STYLE.format(language="Hindi"))
    providers = {"elevenlabs": (elevenlabs_tts.configured, elevenlabs_tts.synthesize),
                 "edge_tts": (edge_tts_provider.configured, edge_tts_provider.synthesize),
                 "gemini": (gemini_tts.configured, gemini)}
    last: Exception | None = None
    order = os.getenv("CARTOON_HINDI_TTS", "gemini,elevenlabs,edge_tts") if kids else os.getenv("HINDI_TTS", "elevenlabs,gemini,edge_tts")
    for name in [p.strip() for p in order.split(",")]:
        configured, synth = providers.get(name, (lambda: False, None))
        if not configured():
            continue
        try:
            return synth(texts, voice, out_dir / name), name
        except Exception as e:
            log.warning("%s narration failed (%s); trying the next provider", name, e)
            last = e
    raise RuntimeError(f"no Hindi narration provider worked: {last or 'none configured (ELEVENLABS_API_KEY / GOOGLE_API_KEY)'}")


def _images(job, lines: list[Line], out_dir: Path) -> list[Path]:
    """One illustration per line (Cloudflare, Kaggle fallback). A line whose image failed reuses the nearest good one."""
    cartoon = job.kind == "cartoon"
    prompts = [characters.enrich_prompt(f"{(ln.image_prompt or ln.text).rstrip('. ')}. {job.image_style}".strip(), ln.text, cartoon=cartoon)
               for ln in lines]
    got = chain.verified_images(prompts, [ln.text for ln in lines], 768, 1152, out_dir)
    good = [i for i, p in enumerate(got) if p]
    if cartoon and len(good) * 2 < len(lines):      # a children's cartoon of text cards is not worth publishing: retry later
        raise ProviderExhausted("genvis", f"cartoon needs illustrations but only {len(good)} of {len(lines)} could be drawn today")
    if not good:
        if os.getenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "true").lower() not in ("1", "true", "yes"):
            raise ProviderExhausted("genvis", "all AI image generators exhausted today")
        log.warning("all AI image generators exhausted today; building Hindi Short with devotional text cards")
        return [cards.text_shot(out_dir / f"card_{i:03d}.png", ln.text, W, H) for i, ln in enumerate(lines)]
    return [got[min(good, key=lambda g: abs(g - i))] for i in range(len(got))]


def render_video(lines: list[Line], audio: list[Path], images: list[Path], mood: str, out_dir: Path,
                 with_music: bool = True) -> tuple[Path, Path, float]:
    """Returns (video with captions + music, voice track, duration)."""
    seg_dir = out_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    durs = [lf_voice.duration(a) for a in audio]
    clips = []
    for i, (img, d) in enumerate(zip(images, durs)):
        clips.append(lf_render.render_kenburns(img, d, seg_dir / f"s{i:03d}.mp4", W, H, FPS, i))
    video_only, voice_wav = out_dir / "video_only.mp4", out_dir / "voice.wav"
    lf_render._concat(clips, video_only, out_dir / "video.txt")
    lf_render._concat(audio, voice_wav, out_dir / "audio.txt")
    total, t, segs = sum(durs), 0.0, []
    for ln, d in zip(lines, durs):
        segs.append((t, d, ln.text))
        t += d
    ass = write_ass(segs, out_dir / "captions.ass")
    sub = f"ass=filename='{_fpath(ass)}':fontsdir='{_fpath(FONT_DIR)}'"
    final = out_dir / "short.mp4"
    music = lf_render._music(mood) if with_music else None
    if music:
        fc = (f"[0:v]{sub}[v];[1:a]volume=0.18[m];[2:a]{lf_render.VOICE_EQ},asplit=2[v1][v2];"
              "[m][v1]sidechaincompress=threshold=0.04:ratio=8:attack=20:release=500[duck];"
              "[duck][v2]amix=inputs=2:duration=shortest:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
        args = ["-i", str(video_only), "-stream_loop", "-1", "-i", str(music), "-i", str(voice_wav), "-filter_complex", fc]
        maps = ["-map", "[v]", "-map", "[a]"]
    else:
        args = ["-i", str(video_only), "-i", str(voice_wav), "-filter_complex", f"[0:v]{sub}[v];[1:a]{lf_render.VOICE_EQ},loudnorm=I=-16:TP=-1.5:LRA=11[a]"]
        maps = ["-map", "[v]", "-map", "[a]"]
    enc = [a for a in lf_render._encode_args() if a != "-an"]
    lf_render._ff(*args, *maps, "-t", f"{total:.3f}", *enc, "-c:a", "aac", "-b:a", "192k",
                  "-movflags", "+faststart", str(final))
    return final, voice_wav, total


def generate(job, work_root: Path):
    """Produce one finished vertical Short in `job.language`. Raises safety.ContentBlocked if the review holds it."""
    from .generate import Result

    out = work_root / f"native-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    status.set_stage("research")
    sources = research.gather(job)
    status.set_stage("script")
    lines, mood = write_script(job, sources)
    for i, text in factcheck.check([ln.text for ln in lines], sources.text, job.topic, "short").items():
        lines[i].text = characters.proofread_devanagari(text)
    n = len(lines)
    kids = job.kind == "cartoon"
    vetted = safety.vet([ln.text for ln in lines] + [ln.image_prompt for ln in lines], job.topic, job.language, "script", kids=kids)
    for ln, text, prompt in zip(lines, vetted[:n], vetted[n:]):
        ln.text, ln.image_prompt = characters.proofread_devanagari(text), prompt
    status.set_stage("voice")
    audio, tts = _tts(job.language, [ln.text for ln in lines], job.voice, out / "tts", kids=kids)
    status.set_stage("visuals")
    images = _images(job, lines, out / "img")
    cards.short_thumbnail(out / "thumbnail.jpg", job.topic, images[0] if images else None)
    status.set_stage("render")
    video, voice_wav, _ = render_video(lines, audio, images, mood, out, with_music=job.music)
    status.set_stage("postprocess")
    final, issues = postprocess.finalize(video, voice_wav)
    for issue in issues:
        log.warning("compliance: %s", issue)
    score = {"language": job.language, "music_mood": mood, "tts": tts,
             "scenes": [{"script_line": ln.text, "visual_prompt": ln.image_prompt} for ln in lines]}
    return Result(video=final, score=score, run_dir=out)
