"""Native vertical Shorts for languages OpenReels cannot do (Hindi): script -> fact-check -> safety review -> narration
(Gemini TTS) -> generated illustrations with Ken Burns motion -> burned-in Devanagari captions (libass + bundled Noto
Sans Devanagari) -> music mix. Returns the same Result shape as generate.generate_video so the pipeline is unchanged."""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from . import animation, archetypes, characters, charsheet, edge_tts_provider, elevenlabs_tts, factcheck, gemini_tts, postprocess, safety, status, storycraft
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
- image_prompt: ONE vivid English sentence describing the illustration for that line (setting, subject, action, light), naming the characters explicitly. Show the physical action & emotion, do not restate the line generically. No text inside the image.
- shot_type: one of wide | medium | closeup | action (vary shot progression across the story).
- motion_prompt: short English camera + character movement cue (e.g. "slow push-in, robes billowing, golden dust drifting").
- speaker: "narrator" or the character name if directly quoting them.
- emotion: one of calm | heroic | tender | tense | joyful | awe.
- sfx: one of bell | conch | flute | wind | thunder | whoosh | none.
Reply with JSON only: {{"music_mood": "<one of: {moods}>", "visual_bible": {{"setting": "shared world", "time_of_day": "light phase", "palette": "3-4 cohesive colours", "lighting": "consistent mood", "camera_arc": "shot progression"}}, "lines": [{{"text": "one sentence in {language}", "image_prompt": "illustration in English", "shot_type": "wide", "motion_prompt": "motion cue", "speaker": "narrator", "emotion": "calm", "sfx": "bell"}}]}}"""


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
- shot_type: one of wide | medium | closeup | action.
- motion_prompt: gentle cheerful cartoon motion cue (e.g. "character blinks and smiles happily, sparkles drifting").
- speaker: "narrator" or the character name if speaking.
- sfx: one of bell | flute | wind | whoosh | none.
Reply with JSON only: {{"music_mood": "<one of: {moods}>", "visual_bible": {{"setting": "shared world", "time_of_day": "bright morning", "palette": "cheerful colours", "lighting": "soft sunlit glow", "camera_arc": "shot progression"}}, "lines": [{{"text": "one sentence in {language}", "image_prompt": "cartoon illustration in English", "shot_type": "wide", "motion_prompt": "motion cue", "speaker": "narrator", "sfx": "bell"}}]}}"""
KIDS_TTS_STYLE = ""


_LAST_BIBLE: dict | None = None


def write_storyboard(job, sources) -> tuple[list[Line], str, dict | None]:
    """The narration lines, music mood, and optional Visual Bible dict."""
    global _LAST_BIBLE
    language, note = LANGUAGES[job.language]
    cast = characters.cast_guide(f"{job.topic} {job.context}")
    if job.kind == "cartoon":
        prompt = CARTOON_PROMPT.format(language=language, script_note=note, topic=job.topic, n="8-10", moods=", ".join(MOODS),
                                       sources=(sources.text[:6000] or "(none: rely on the well-known telling)"),
                                       cast=f"\n{cast}\n" if cast else "")
        lines, mood, bible = _storyboard_from(prompt)
        _LAST_BIBLE = bible
        return lines, mood, bible
    arch = archetypes.EPIC_ARCHETYPES.get(getattr(job, "archetype", None) or "") or archetypes.detect_archetype(job.topic, job.context)
    arch_guide = archetypes.prompt_guidance(arch, job.language)
    prompt = SCRIPT_PROMPT.format(language=language, script_note=note, topic=job.topic, n="7-9", moods=", ".join(MOODS),
                                  sources=(sources.text[:6000] or "(none: rely on the well-known traditional telling)"),
                                  cast=f"\n{cast}\n" if cast else "", arch_guide=arch_guide)
    lines, mood, bible = _storyboard_from(prompt)
    _LAST_BIBLE = bible
    return lines, mood, bible


def write_script(job, sources) -> tuple[list[Line], str]:
    """The narration lines (with image ideas) and a music mood. Retries the LLM up to 3 times on unusable replies."""
    lines, mood, _ = write_storyboard(job, sources)
    return lines, mood


def _storyboard_from(prompt: str) -> tuple[list[Line], str, dict | None]:
    for attempt in range(3):
        try:
            data = md.extract_json(md.chat(prompt, temperature=0.6))
            lines = script_mod._lines(data)
            if not 5 <= len(lines) <= 12:
                raise ValueError(f"{len(lines)} lines")
            for ln in lines:
                ln.text = characters.proofread_devanagari(ln.text)
            mood = data.get("music_mood")
            return lines, (mood if mood in MOODS else MOODS[0]), storycraft.extract_visual_bible_dict(data)
        except Exception as e:
            log.warning("short script attempt %d failed: %s", attempt + 1, e)
    raise RuntimeError("could not write the short script")


def ass_time(t: float) -> str:
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def chunks(text: str, max_words: int = 4) -> list[str]:
    words = text.split()
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)] or [""]


def write_ass(segments: list[tuple[float, float, str]], path: Path, karaoke: bool | None = None) -> Path:
    """Burned-in captions: word-by-word gold karaoke sweep when KARAOKE_CAPTIONS=true, or static short chunks."""
    use_k = (os.getenv("KARAOKE_CAPTIONS", "true").lower() in ("1", "true", "yes")) if karaoke is None else karaoke
    # SecondaryColour is pre-highlight white; PrimaryColour fills to radiant gold as \kf sweeps across each word.
    primary = "&H003CE6FF" if use_k else "&H00FFFFFF"
    secondary = "&H00FFFFFF" if use_k else "&H000000FF"
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,"
            "StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            f"Style: Default,{FONT_NAME},96,{primary},{secondary},&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,400,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    events = []
    for start, dur, text in segments:
        if use_k:
            t = start
            for d, tagged in storycraft.karaoke_chunks(text, dur):
                events.append(f"Dialogue: 0,{ass_time(t)},{ass_time(t + d)},Default,,0,0,0,,{tagged}")
                t += d
        else:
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
            return gemini_tts.synthesize(t, os.getenv("CARTOON_GEMINI_VOICE", "Leda"), o, style=KIDS_TTS_STYLE)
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


def _images(job, lines: list[Line], out_dir: Path, bible: storycraft.VisualBible | None = None) -> list[Path]:
    """One consistent illustration per line: visual bible + cached character reference sheets + optional Gemini
    reference-image editing, falling back cleanly to genvis.chain (Cloudflare/Pollinations/Nereo/Kaggle)."""
    cartoon = job.kind == "cartoon"
    vb = bible or storycraft.build_visual_bible(job, lines)
    prompts = [storycraft.compose_shot_prompt(ln, i, vb, job, cartoon=cartoon) for i, ln in enumerate(lines)]
    ep_refs = charsheet.ensure_episode_sheets(lines, job)
    line_refs = charsheet.ref_images_for_lines(lines, ep_refs)
    got: list[Path | None] = [None] * len(prompts)
    missing_idx: list[int] = []
    for i, (prompt, refs) in enumerate(zip(prompts, line_refs)):
        frame = charsheet.generate_consistent_frame(prompt, refs, out_dir / f"ref_{i:03d}.png")
        if frame:
            got[i] = frame
        else:
            missing_idx.append(i)
    if missing_idx:
        filled = chain.verified_images([prompts[i] for i in missing_idx], [lines[i].text for i in missing_idx],
                                       768, 1152, out_dir)
        for idx, path in zip(missing_idx, filled):
            got[idx] = path
    good = [i for i, p in enumerate(got) if p]
    if good and len(good) * 2 < len(lines) and os.getenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "false").lower() not in ("1", "true", "yes"):
        raise ProviderExhausted("genvis", f"only {len(good)} of {len(lines)} unique illustrations could be drawn today")
    if cartoon and len(good) * 2 < len(lines):      # a children's cartoon of text cards is not worth publishing: retry later
        raise ProviderExhausted("genvis", f"cartoon needs illustrations but only {len(good)} of {len(lines)} could be drawn today")
    if not good:
        if os.getenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "false").lower() not in ("1", "true", "yes"):
            raise ProviderExhausted("genvis", "all AI image generators exhausted today")
        log.warning("all AI image generators exhausted today; building Hindi Short with devotional text cards")
        return [cards.text_shot(out_dir / f"card_{i:03d}.png", ln.text, W, H) for i, ln in enumerate(lines)]
    return [got[min(good, key=lambda g: abs(g - i))] for i in range(len(got))]


def render_video(lines: list[Line], audio: list[Path], images: list[Path], mood: str, out_dir: Path,
                 with_music: bool = True, bible: storycraft.VisualBible | None = None) -> tuple[Path, Path, float]:
    """Returns (video with animated shots, dissolves, karaoke captions + SFX + music, voice track, duration)."""
    durs = [lf_voice.duration(a) for a in audio]
    vb = bible or storycraft.VisualBible(
        setting="epic landscape", time_of_day="golden hour", palette="warm gold and crimson",
        lighting="cinematic warm light", camera_arc="wide to closeup", seed=42,
    )
    clips = animation.animate_storyboard(lines, images, durs, vb, out_dir, W, H, FPS, audio_segs=audio)
    video_only, voice_wav = out_dir / "video_only.mp4", out_dir / "voice.wav"
    try:
        xfade_sec = float(os.getenv("SHORT_XFADE_SEC", "0.22"))
    except ValueError:
        xfade_sec = 0.22
    animation.concat_with_xfade(clips, durs, video_only, xfade_sec=xfade_sec)
    lf_render._concat(audio, voice_wav, out_dir / "audio.txt")
    total, t, segs = sum(durs), 0.0, []
    for ln, d in zip(lines, durs):
        segs.append((t, d, ln.text))
        t += d
    ass = write_ass(segs, out_dir / "captions.ass")
    final = out_dir / "short.mp4"
    music = lf_render._music(mood) if with_music else None
    animation.mix_audio_with_sfx(video_only, voice_wav, lines, durs, ass, FONT_DIR, music, total, final, out_dir / "sfx")
    return final, voice_wav, total


def generate(job, work_root: Path):
    """Produce one finished vertical Short in `job.language`. Raises safety.ContentBlocked if the review holds it."""
    from .generate import Result

    out = work_root / f"native-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    status.set_stage("research")
    sources = research.gather(job)
    status.set_stage("script")
    global _LAST_BIBLE
    _LAST_BIBLE = None
    lines, mood = write_script(job, sources)
    raw_bible = _LAST_BIBLE
    for i, text in factcheck.check([ln.text for ln in lines], sources.text, job.topic, "short").items():
        lines[i].text = characters.proofread_devanagari(text)
    n = len(lines)
    kids = job.kind == "cartoon"
    vetted = safety.vet([ln.text for ln in lines] + [ln.image_prompt for ln in lines], job.topic, job.language, "script", kids=kids)
    for ln, text, prompt in zip(lines, vetted[:n], vetted[n:]):
        ln.text, ln.image_prompt = characters.proofread_devanagari(text), prompt
    status.set_stage("voice")
    audio, tts = animation.synthesize_multivoice(
        lines, job.voice, job.language, out / "tts",
        lambda texts, v, od: _tts(job.language, texts, v, od, kids=kids),
        kids=kids,
    )
    status.set_stage("visuals")
    vb = storycraft.build_visual_bible(job, lines, raw_bible=raw_bible)
    images = _images(job, lines, out / "img", bible=vb)
    cards.short_thumbnail(out / "thumbnail.jpg", job.topic, images[0] if images else None)
    status.set_stage("render")
    video, voice_wav, _ = render_video(lines, audio, images, mood, out, with_music=job.music, bible=vb)
    status.set_stage("postprocess")
    final, issues = postprocess.finalize(video, voice_wav)
    for issue in issues:
        log.warning("compliance: %s", issue)
    score = {"language": job.language, "music_mood": mood, "tts": tts,
             "scenes": [{"script_line": ln.text, "visual_prompt": ln.image_prompt} for ln in lines]}
    return Result(video=final, score=score, run_dir=out)
