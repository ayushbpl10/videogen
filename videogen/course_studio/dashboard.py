"""Self-contained read-only web & static dashboard for Course Studio.

Shows every course discovered in `config/courses/*.yaml`, per-lecture build/render/QA/publish
status, Udemy bundle status, and platform adapter readiness (never exposing secret values).

Security: live server binds to `127.0.0.1` by default and validates all served static paths
strictly stay inside `library_root` or `bundles_dir`.
"""
from __future__ import annotations

import html
import json
import mimetypes
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .economics import calculate_economics
from .manifest import load_manifest, resolve_artifact
from .portals import PORTAL_STATUSES, PortalProgressStore, derive_portal_row
from .publishers import PUBLISHERS, list_publishers
from .review_gate import ReviewGateStore, SIGN_OFF_CHECKS
from .state import PublishLedger
from .storyboard import load_storyboard
from .workflow import WorkflowStore


def _rel_link(target: Path, base: Path) -> str:
    try:
        return Path(os.path.relpath(target.resolve(), base.resolve())).as_posix()
    except ValueError:
        return target.as_posix()


def collect_status(
    *,
    manifests_dir: Path = Path("config/courses"),
    courses_dir: Path = Path("courses"),
    library_root: Path = Path("data/courses"),
    bundles_dir: Path = Path("data/bundles"),
    link_base: Path | None = None,
) -> dict[str, Any]:
    """Collect a JSON-serializable status snapshot across all courses and publishing platforms."""
    base = link_base or library_root
    platforms = list_publishers()
    portal_store = PortalProgressStore.load(library_root / "portal_progress.json")
    courses_out: list[dict[str, Any]] = []

    totals = {
        "courses": 0,
        "lectures": 0,
        "storyboards": 0,
        "built": 0,
        "slides": 0,
        "videos": 0,
        "srts": 0,
        "notes": 0,
        "code_zips": 0,
        "quizzes": 0,
        "udemy_csvs": 0,
        "published": 0,
        "duration_sec": 0.0,
        "planned_duration_sec": 0,
        "shared_lectures": 0,
        "human_audio": 0,
        "portal_live": 0,
        "portal_ready": 0,
        "portal_blocked": 0,
        "gate_pass": 0,
        "gate_attention": 0,
        "gate_fail": 0,
        "gate_human_approved": 0,
    }

    manifest_files = sorted(manifests_dir.glob("*.yaml")) if manifests_dir.is_dir() else []
    for mf in manifest_files:
        course = load_manifest(mf)
        course_lib = library_root / course.id
        ledger = PublishLedger.load(course_lib / "publish_ledger.json")
        wf_store = WorkflowStore.load(course_lib / "workflow_state.json", course_id=course.id)
        rg_store = ReviewGateStore.load(course_lib / "review_gate.json", course_id=course.id)
        rg_report = course_lib / "REVIEW_GATE_REPORT.md"
        review_report = course_lib / "COURSE_REVIEW_REPORT.md"
        udemy_dir = bundles_dir / course.id / "udemy"
        udemy_guide = udemy_dir / "UDEMY_UPLOAD_GUIDE.md"
        udemy_quiz_dir = udemy_dir / "quizzes"
        udemy_csvs = len(list(udemy_quiz_dir.glob("*.csv"))) if udemy_quiz_dir.is_dir() else 0

        c_stats = {
            "lectures": 0,
            "storyboards": 0,
            "built": 0,
            "slides": 0,
            "videos": 0,
            "srts": 0,
            "notes": 0,
            "code_zips": 0,
            "quizzes": 0,
            "udemy_csvs": udemy_csvs,
            "published": 0,
            "duration_sec": 0.0,
            "planned_duration_sec": 0,
            "shared_lectures": 0,
            "human_audio": 0,
        }
        platform_counts: dict[str, int] = {p["name"]: 0 for p in platforms}
        platform_failed: dict[str, int] = {p["name"]: 0 for p in platforms}
        platform_last_error: dict[str, str] = {p["name"]: "" for p in platforms}
        platform_last_at: dict[str, str] = {p["name"]: "" for p in platforms}
        platform_urls: dict[str, str] = {}
        for p in platforms:
            cref = ledger.get_course_ref(course.id, p["name"])
            if cref and cref.get("url"):
                platform_urls[p["name"]] = str(cref["url"])
        rg_summary = {"pass": 0, "needs_attention": 0, "fail": 0, "not_audited": 0, "human_approved": 0, "changes_requested": 0, "avg_score": 0.0}
        rg_scores: list[int] = []
        sections_out: list[dict[str, Any]] = []

        for sec in course.sections:
            lec_rows: list[dict[str, Any]] = []
            for lec in sec.lectures:
                src_course = lec.source_course or course.id
                src_lec = lec.source_lecture or lec.id
                src_dir = courses_dir / src_course / src_lec
                sb_path = src_dir / "storyboard.json"
                has_sb = sb_path.is_file()
                is_shared = bool(lec.source_course or lec.source_lecture)

                est_sec = 0.0
                scene_count = 0
                if has_sb:
                    sb = load_storyboard(sb_path)
                    est_sec = sb.total_estimated_sec
                    scene_count = len(sb.scenes)

                art = resolve_artifact(lec, course_lib)
                slides_dir = art.directory / "slides"
                slides_count = len(list(slides_dir.glob("*.svg"))) if slides_dir.is_dir() else 0
                has_preview = (art.directory / "preview.html").is_file()
                has_video = bool(art.video and art.video.is_file())
                has_srt = bool(art.captions_srt and art.captions_srt.is_file())
                vtt_file = art.directory / "captions_en.vtt"
                has_vtt = vtt_file.is_file()
                transcript_file = art.directory / "transcript_en.txt"
                has_transcript = transcript_file.is_file()
                has_notes = bool(art.notes_md and art.notes_md.is_file())
                has_code = bool(art.code_zip and art.code_zip.is_file())
                has_quiz = bool(art.quiz_json and art.quiz_json.is_file())
                has_human = bool(art.narration_override and art.narration_override.is_file())
                has_udemy_csv = (udemy_quiz_dir / f"{lec.file_stem}-quiz.csv").is_file()
                is_built = has_preview and slides_count > 0

                pub_entries: dict[str, dict[str, str]] = {}
                any_published = False
                for p in platforms:
                    pname = p["name"]
                    entry = ledger.get_lecture_entry(lec.id, pname)
                    if entry:
                        st = str(entry.get("status", ""))
                        pub_entries[pname] = {
                            "status": st,
                            "url": str(entry.get("remote_url", "")),
                            "error": str(entry.get("error", "")),
                        }
                        if st == "published":
                            if pname != "udemy_bundle" or has_video:
                                platform_counts[pname] = platform_counts.get(pname, 0) + 1
                            if has_video and pname != "udemy_bundle":
                                any_published = True
                        elif st == "failed":
                            platform_failed[pname] = platform_failed.get(pname, 0) + 1
                            err_s = str(entry.get("error", ""))
                            if err_s:
                                platform_last_error[pname] = err_s
                        ts_s = str(entry.get("updated_at", ""))
                        if ts_s and ts_s > platform_last_at.get(pname, ""):
                            platform_last_at[pname] = ts_s

                wf_entry = wf_store.get(lec.id)
                wf_status = str(wf_entry.get("status") or "")
                if wf_status:
                    overall_status = wf_status
                elif has_video and any_published:
                    overall_status = "published"
                elif has_video:
                    overall_status = "ready_mp4"
                elif is_built:
                    overall_status = "built"
                elif has_sb:
                    overall_status = "authored"
                else:
                    overall_status = "planned"

                c_stats["lectures"] += 1
                c_stats["storyboards"] += int(has_sb)
                c_stats["built"] += int(is_built)
                c_stats["slides"] += slides_count
                c_stats["videos"] += int(has_video)
                c_stats["srts"] += int(has_srt)
                c_stats["notes"] += int(has_notes)
                c_stats["code_zips"] += int(has_code)
                c_stats["quizzes"] += int(has_quiz)
                c_stats["published"] += int(any_published)
                c_stats["duration_sec"] = round(c_stats["duration_sec"] + est_sec, 1)
                c_stats["planned_duration_sec"] += lec.duration_target_sec
                c_stats["shared_lectures"] += int(is_shared)
                c_stats["human_audio"] += int(has_human)

                rg_entry = rg_store.get(lec.id)
                rg_auto = rg_entry.get("auto") or {}
                rg_human = rg_entry.get("human") or {}
                if rg_auto:
                    v = str(rg_auto.get("verdict") or "needs_attention")
                    rg_summary[v] = rg_summary.get(v, 0) + 1
                    rg_scores.append(int(rg_auto.get("score") or 0))
                    if v == "pass":
                        totals["gate_pass"] += 1
                    elif v == "fail":
                        totals["gate_fail"] += 1
                    else:
                        totals["gate_attention"] += 1
                else:
                    rg_summary["not_audited"] += 1
                hs = str(rg_human.get("status") or "pending")
                if hs == "approved":
                    rg_summary["human_approved"] += 1
                    totals["gate_human_approved"] += 1
                elif hs == "changes_requested":
                    rg_summary["changes_requested"] += 1

                lec_rows.append({
                    "id": lec.id,
                    "title": lec.title,
                    "file_stem": lec.file_stem,
                    "jdk": lec.jdk,
                    "feature_stage": lec.feature_stage,
                    "stage_badge": lec.stage_badge,
                    "jeps": list(lec.jeps),
                    "preview_free": lec.preview_free,
                    "is_shared": is_shared,
                    "source": f"{src_course}/{src_lec}" if is_shared else "",
                    "overall_status": overall_status,
                    "workflow_errors": list(wf_entry.get("errors") or []),
                    "workflow_warnings": list(wf_entry.get("warnings") or []),
                    "workflow_blockers": list(wf_entry.get("blockers") or []),
                    "approved_by": str(wf_entry.get("approved_by") or ""),
                    "has_storyboard": has_sb,
                    "scenes": scene_count,
                    "slides": slides_count,
                    "est_duration_sec": round(est_sec, 1),
                    "has_video": has_video,
                    "has_srt": has_srt,
                    "has_vtt": has_vtt,
                    "has_transcript": has_transcript,
                    "has_notes": has_notes,
                    "has_code": has_code,
                    "has_quiz": has_quiz,
                    "has_human_audio": has_human,
                    "has_udemy_csv": has_udemy_csv,
                    "links": {
                        "preview": _rel_link(art.directory / "preview.html", base) if has_preview else "",
                        "notes": _rel_link(art.notes_md, base) if has_notes and art.notes_md else "",
                        "code": _rel_link(art.code_zip, base) if has_code and art.code_zip else "",
                        "quiz": _rel_link(art.quiz_json, base) if has_quiz and art.quiz_json else "",
                        "srt": _rel_link(art.captions_srt, base) if has_srt and art.captions_srt else "",
                        "vtt": _rel_link(vtt_file, base) if has_vtt else "",
                        "transcript": _rel_link(transcript_file, base) if has_transcript else "",
                        "video": _rel_link(art.video, base) if has_video and art.video else "",
                    },
                    "publishes": pub_entries,
                    "review_gate": {
                        "audited": bool(rg_auto),
                        "verdict": str(rg_auto.get("verdict") or "not_audited"),
                        "score": int(rg_auto.get("score") or 0),
                        "scores": rg_auto.get("scores") or {},
                        "errors_count": int(rg_auto.get("errors_count") or 0),
                        "warnings_count": int(rg_auto.get("warnings_count") or 0),
                        "findings": list(rg_auto.get("findings") or []),
                        "metrics": rg_auto.get("metrics") or {},
                        "checked_at": str(rg_auto.get("checked_at") or ""),
                        "human": {
                            "status": hs,
                            "checks": dict(rg_human.get("checks") or {k: False for k, _ in SIGN_OFF_CHECKS}),
                            "reviewer": str(rg_human.get("reviewer") or ""),
                            "note": str(rg_human.get("note") or ""),
                            "updated_at": str(rg_human.get("updated_at") or ""),
                        },
                    },
                })

            sections_out.append({
                "id": sec.id,
                "index": sec.index,
                "title": sec.title,
                "lectures": lec_rows,
            })

        totals["courses"] += 1
        for k in (
            "lectures", "storyboards", "built", "slides", "videos", "srts",
            "notes", "code_zips", "quizzes", "udemy_csvs", "published",
            "planned_duration_sec", "shared_lectures", "human_audio",
        ):
            totals[k] += int(c_stats[k])
        totals["duration_sec"] = round(totals["duration_sec"] + c_stats["duration_sec"], 1)

        portal_rows = [
            derive_portal_row(
                course_id=course.id,
                portal_info=p,
                total_lectures=c_stats["lectures"],
                mp4_count=c_stats["videos"],
                published_count=platform_counts.get(p["name"], 0),
                failed_count=platform_failed.get(p["name"], 0),
                last_error=platform_last_error.get(p["name"], ""),
                last_ledger_at=platform_last_at.get(p["name"], ""),
                remote_url=platform_urls.get(p["name"], ""),
                manual_entry=portal_store.get(course.id, p["name"]),
            )
            for p in platforms
        ]
        for pr in portal_rows:
            if pr["status"] == "live":
                totals["portal_live"] += 1
            elif pr["status"] == "ready_to_upload":
                totals["portal_ready"] += 1
            elif pr["status"] == "blocked":
                totals["portal_blocked"] += 1

        if rg_scores:
            rg_summary["avg_score"] = round(sum(rg_scores) / len(rg_scores), 1)
        cover_png = course_lib / "course_cover.png"
        cover_svg = course_lib / "course_cover.svg"
        cover_path = cover_png if cover_png.is_file() else (cover_svg if cover_svg.is_file() else None)
        first_lec = course.all_lectures()[0] if course.all_lectures() else None
        promo_video = (course_lib / first_lec.id / "video_1080p.mp4") if first_lec else None
        courses_out.append({
            "id": course.id,
            "title": course.title,
            "subtitle": course.subtitle,
            "audience": course.audience,
            "jdk_baseline": course.jdk_baseline,
            "jdk_latest": course.jdk_latest,
            "ai_assisted": course.ai_assisted,
            "targets": list(course.targets),
            "udemy_guide_exists": udemy_guide.is_file(),
            "udemy_guide_link": _rel_link(udemy_guide, base) if udemy_guide.is_file() else "",
            "review_report_link": _rel_link(review_report, base) if review_report.is_file() else "",
            "review_gate_report_link": _rel_link(rg_report, base) if rg_report.is_file() else "",
            "course_index_link": _rel_link(course_lib / "index.html", base) if (course_lib / "index.html").is_file() else "",
            "cover_link": _rel_link(cover_path, base) if cover_path else "",
            "promo_video_link": _rel_link(promo_video, base) if (promo_video and promo_video.is_file()) else "",
            "stats": c_stats,
            "platform_counts": platform_counts,
            "platform_urls": platform_urls,
            "portals": portal_rows,
            "review_gate_summary": rg_summary,
            "sections": sections_out,
        })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "totals": totals,
        "platforms": platforms,
        "portal_statuses": list(PORTAL_STATUSES),
        "sign_off_checks": [{"key": k, "label": lbl} for k, lbl in SIGN_OFF_CHECKS],
        "economics": calculate_economics(list_price_inr=1000.0, discount_pct=50.0, monthly_sales=10, fx_usd_inr=84.0, country="IN"),
        "courses": courses_out,
    }


def render_dashboard_html(snapshot: dict[str, Any]) -> str:
    """Render a self-contained dark-theme HTML dashboard from a status snapshot (no CDN)."""
    esc = html.escape
    payload = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/")
    totals = snapshot["totals"]
    configured_count = sum(1 for p in snapshot["platforms"] if p.get("configured") == "yes")
    total_platforms = len(snapshot["platforms"])

    def _card(label: str, value: str, sub: str = "", cls: str = "") -> str:
        sub_html = f'<div class="kpi-sub">{esc(sub)}</div>' if sub else ""
        return f'<div class="kpi {cls}"><div class="kpi-val">{esc(value)}</div><div class="kpi-lbl">{esc(label)}</div>{sub_html}</div>'

    kpis = "".join([
        _card("Courses", str(totals["courses"]), f"{totals['shared_lectures']} reused modules"),
        _card("Lectures", str(totals["lectures"]), f"{totals['storyboards']}/{totals['lectures']} authored"),
        _card("Built Previews", str(totals["built"]), f"{totals['slides']} SVG slides"),
        _card("MP4s Rendered", str(totals["videos"]), f"{totals['human_audio']} human audio", "warn" if totals["videos"] == 0 else "ok"),
        _card("Quizzes & CSVs", str(totals["quizzes"]), f"{totals['udemy_csvs']} Udemy CSVs"),
        _card("Code ZIPs", str(totals["code_zips"]), f"{totals['notes']} notes · {totals['srts']} SRTs"),
        _card("Draft Duration", f"{totals['duration_sec'] / 60:.1f}m", f"Target {totals['planned_duration_sec'] // 60}m"),
        _card("Review Gate", f"{totals.get('gate_pass', 0)} pass", f"{totals.get('gate_fail', 0)} fail · {totals.get('gate_attention', 0)} attn · {totals.get('gate_human_approved', 0)} signed", "preview" if totals.get("gate_fail", 0) else ("ok" if totals.get("gate_pass", 0) else "warn")),
        _card("Portals Ready", f"{configured_count}/{total_platforms}", f"{totals.get('portal_live', 0)} live · {totals.get('portal_ready', 0)} ready · {totals.get('portal_blocked', 0)} blocked"),
    ])

    plat_rows = "".join(
        f'<tr><td><strong>{esc(p["name"])}</strong></td>'
        f'<td><span class="pill tier">{esc(p["tier"])}</span></td>'
        f'<td><span class="pill {"ok" if p["configured"] == "yes" else "off"}">'
        f'{"configured" if p["configured"] == "yes" else "not configured"}</span></td></tr>'
        for p in snapshot["platforms"]
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Course Studio Dashboard — Java 25–27 Series</title>
<style>
  :root {{
    --bg:#0c111b; --panel:#141c2b; --panel-2:#1b2538; --border:#2a3750;
    --text:#eceff4; --muted:#9aa7be; --accent:#f5b82e; --cyan:#62d0d8;
    --green:#8fbc6a; --red:#e06c75; --purple:#b48ead;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:DejaVu Sans, Segoe UI, Inter, Arial, sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  header {{ padding:22px 32px; background:linear-gradient(90deg,#101829,#18253e); border-bottom:2px solid var(--accent); display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; }}
  header h1 {{ margin:0; font-size:24px; color:var(--accent); }}
  header .sub {{ color:var(--muted); font-size:13px; }}
  main {{ max-width:1360px; margin:0 auto; padding:24px 28px 64px; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-bottom:22px; }}
  .kpi {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:14px 16px; }}
  .kpi.ok {{ border-color:var(--green); }} .kpi.warn {{ border-color:var(--accent); }} .kpi.preview {{ border-color:var(--red); }}
  .kpi-val {{ font-size:26px; font-weight:800; color:var(--text); }}
  .kpi-lbl {{ font-size:12px; color:var(--cyan); text-transform:uppercase; letter-spacing:.05em; margin-top:2px; }}
  .kpi-sub {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .grid-2 {{ display:grid; grid-template-columns:2fr 1fr; gap:16px; margin-bottom:22px; }}
  @media (max-width:900px) {{ .grid-2 {{ grid-template-columns:1fr; }} }}
  .panel {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:18px 20px; }}
  .panel h2 {{ margin:0 0 12px; font-size:17px; color:var(--cyan); }}
  .course-card {{ background:var(--panel-2); border:1px solid var(--border); border-radius:10px; padding:14px 16px; margin-bottom:12px; cursor:pointer; transition:.15s; }}
  .course-card:hover, .course-card.active {{ border-color:var(--accent); }}
  .course-card h3 {{ margin:0 0 4px; font-size:16px; color:var(--text); }}
  .course-meta {{ font-size:12px; color:var(--muted); margin-bottom:10px; }}
  .bar {{ height:8px; background:#0d131f; border-radius:5px; overflow:hidden; display:flex; margin-bottom:6px; }}
  .bar .seg-pub {{ background:var(--green); }} .bar .seg-mp4 {{ background:var(--cyan); }} .bar .seg-built {{ background:var(--accent); }}
  .bar-legend {{ font-size:11px; color:var(--muted); display:flex; gap:14px; flex-wrap:wrap; }}
  .course-links {{ margin-top:8px; display:flex; gap:12px; font-size:12px; }}
  a {{ color:#88c0d0; text-decoration:none; }} a:hover {{ text-decoration:underline; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:9px 10px; border-bottom:1px solid #202c44; vertical-align:top; }}
  th {{ color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.05em; position:sticky; top:0; background:var(--panel); }}
  .controls {{ display:flex; gap:10px; flex-wrap:wrap; margin-bottom:14px; align-items:center; }}
  input, select {{ background:var(--panel-2); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 12px; font-size:13px; }}
  input {{ min-width:240px; flex:1; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:10px; font-size:11px; font-weight:700; border:1px solid var(--border); margin:1px 2px; }}
  .pill.ok {{ color:var(--green); border-color:var(--green); }}
  .pill.built {{ color:var(--accent); border-color:var(--accent); }}
  .pill.off {{ color:var(--muted); }}
  .pill.preview {{ color:var(--red); border-color:var(--red); }}
  .pill.incubator {{ color:var(--purple); border-color:var(--purple); }}
  .pill.tier {{ color:var(--cyan); }}
  .sec-row td {{ background:#111a2c; color:var(--cyan); font-weight:700; font-size:13px; }}
  .assets a {{ margin-right:8px; font-size:12px; }}
  .muted {{ color:var(--muted); font-size:12px; }}
  .btn {{ background:var(--panel-2); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:5px 10px; font-size:12px; font-weight:700; cursor:pointer; }}
  .btn:hover {{ border-color:var(--accent); color:var(--accent); }}
  .btn.primary {{ background:var(--accent); color:#0c111b; border-color:var(--accent); }}
  .btn.primary:hover {{ opacity:.9; color:#0c111b; }}
  .portal-bar {{ height:6px; width:100%; min-width:80px; background:#0d131f; border-radius:4px; overflow:hidden; margin-top:4px; }}
  .portal-bar > div {{ height:100%; background:var(--green); }}
  .modal-backdrop {{ position:fixed; inset:0; background:rgba(6,10,18,.78); display:none; align-items:center; justify-content:center; z-index:100; padding:16px; }}
  .modal-backdrop.open {{ display:flex; }}
  .modal {{ background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:20px 22px; width:100%; max-width:520px; max-height:90vh; overflow-y:auto; }}
  .modal h3 {{ margin:0 0 12px; color:var(--accent); font-size:17px; }}
  .field {{ margin-bottom:12px; }}
  .field label {{ display:block; font-size:11px; color:var(--cyan); text-transform:uppercase; letter-spacing:.05em; margin-bottom:4px; }}
  .field input, .field select, .field textarea {{ width:100%; min-width:0; background:var(--panel-2); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:13px; }}
  .chk-list {{ display:grid; grid-template-columns:1fr 1fr; gap:6px; }}
  .chk-item {{ display:flex; align-items:center; gap:6px; font-size:12px; color:var(--text); background:var(--panel-2); border:1px solid var(--border); border-radius:8px; padding:6px 8px; cursor:pointer; }}
  .chk-item input {{ width:auto; min-width:0; margin:0; }}
  .modal-actions {{ display:flex; justify-content:flex-end; gap:8px; margin-top:14px; }}
  .guide-card {{ background:var(--panel-2); border:1px solid var(--border); border-radius:10px; margin-bottom:10px; overflow:hidden; }}
  .guide-card summary {{ cursor:pointer; padding:11px 14px; display:flex; align-items:center; justify-content:space-between; gap:10px; font-weight:700; list-style:none; }}
  .guide-card summary::-webkit-details-marker {{ display:none; }}
  .guide-card summary:hover {{ background:#1f2b42; }}
  .guide-body {{ padding:0 14px 14px; border-top:1px solid #233049; font-size:13px; }}
  .guide-body ol, .guide-body ul {{ margin:8px 0; padding-left:20px; }}
  .guide-body li {{ margin-bottom:4px; }}
  .cmd-box {{ display:flex; align-items:flex-start; gap:8px; background:#090e17; border:1px solid var(--border); border-radius:8px; padding:8px 10px; margin:8px 0; }}
  .cmd-box code {{ flex:1; white-space:pre-wrap; word-break:break-word; font-size:12px; color:#d8dee9; }}
  .nav-tabs {{ position:sticky; top:0; z-index:50; background:rgba(12,17,27,.95); backdrop-filter:blur(8px); border-bottom:1px solid var(--border); display:flex; gap:6px; padding:10px 28px; flex-wrap:wrap; align-items:center; }}
  .nav-tab {{ background:var(--panel); color:var(--muted); border:1px solid var(--border); border-radius:999px; padding:7px 15px; font-size:13px; font-weight:700; cursor:pointer; transition:.15s; }}
  .nav-tab:hover {{ color:var(--text); border-color:var(--cyan); }}
  .nav-tab.active {{ background:var(--accent); color:#0c111b; border-color:var(--accent); }}
  .tab-pane {{ display:none; }}
  .tab-pane.active {{ display:block; }}
  .course-switcher {{ margin-left:auto; display:flex; align-items:center; gap:8px; font-size:12px; color:var(--muted); }}
  .course-switcher select {{ padding:6px 10px; font-size:12px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Course Studio Dashboard</h1>
    <div class="sub">Generated: {esc(snapshot["generated_at"])} · Local status &amp; portal progress tracker (no secrets exposed)</div>
  </div>
  <div class="sub">Courses: {totals["courses"]} · Lectures: {totals["lectures"]} · Slides: {totals["slides"]}</div>
</header>
<nav class="nav-tabs" aria-label="Dashboard sections">
  <button class="nav-tab active" data-tab="overview" type="button" onclick="switchTab('overview')">Overview</button>
  <button class="nav-tab" data-tab="portals" type="button" onclick="switchTab('portals')">Portals &amp; Progress</button>
  <button class="nav-tab" data-tab="strategy" type="button" onclick="switchTab('strategy')">Payout &amp; Strategy</button>
  <button class="nav-tab" data-tab="lectures" type="button" onclick="switchTab('lectures')">Review Gate &amp; Lectures</button>
  <button class="nav-tab" data-tab="guides" type="button" onclick="switchTab('guides')">Setup Guides</button>
  <div class="course-switcher">
    <label for="global-course">Course:</label>
    <select id="global-course" onchange="selectCourse(this.value)"></select>
  </div>
</nav>
<main>
  <div id="pane-overview" class="tab-pane active">
  <section class="kpi-grid">{kpis}</section>
  <section class="grid-2">
    <div class="panel">
      <h2>Courses</h2>
      <div id="courses"></div>
    </div>
    <div class="panel">
      <h2>Publishing Platforms</h2>
      <table>
        <thead><tr><th>Platform</th><th>Tier</th><th>Status</th></tr></thead>
        <tbody>{plat_rows}</tbody>
      </table>
      <p class="muted" style="margin-top:10px;">Set platform tokens in <code>.env</code> to enable automated API publishing. Udemy uses the ToS-compliant <code>udemy_bundle</code> exporter.</p>
    </div>
  </section>
  </div>
  <div id="pane-portals" class="tab-pane">
  <section class="panel" style="margin-bottom:22px;">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      <h2 id="portal-title" style="margin:0;">Portal Progress Tracker</h2>
      <span id="portal-mode" class="muted"></span>
    </div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr>
            <th>Portal</th><th>Tier</th><th>Status</th><th>Uploads</th>
            <th>Checklist</th><th>Next Action</th><th>Link</th><th>Update</th>
          </tr>
        </thead>
        <tbody id="portal-rows"></tbody>
      </table>
    </div>
  </section>
  <section class="panel">
    <h2>Additional Marketplaces &amp; Eligibility</h2>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr>
            <th>Platform</th><th>Region</th><th>Self-Serve</th><th>AI Policy</th>
            <th>Payout / Fee</th><th>How</th><th>Verdict</th>
          </tr>
        </thead>
        <tbody id="extra-mkt-rows"></tbody>
      </table>
    </div>
  </section>
  </div>
  <div id="portal-modal" class="modal-backdrop" onclick="if(event.target===this) closePortalModal()">
    <div class="modal">
      <h3 id="pm-title">Update Portal Progress</h3>
      <div class="field">
        <label for="pm-status">Status</label>
        <select id="pm-status"></select>
      </div>
      <div class="field">
        <label for="pm-url">Live Course / Playlist URL (http/https)</label>
        <input id="pm-url" type="url" placeholder="https://www.udemy.com/course/..."/>
      </div>
      <div class="field">
        <label>Milestones</label>
        <div id="pm-checks" class="chk-list"></div>
      </div>
      <div class="field">
        <label for="pm-notes">Notes</label>
        <textarea id="pm-notes" rows="3" placeholder="Optional notes, reviewer feedback, upload dates..."></textarea>
      </div>
      <div id="pm-error" class="muted" style="color:var(--red);"></div>
      <div class="modal-actions">
        <button class="btn" type="button" onclick="closePortalModal()">Cancel</button>
        <button id="pm-save" class="btn primary" type="button" onclick="savePortalModal()">Save</button>
      </div>
    </div>
  </div>
  <div id="rg-modal" class="modal-backdrop" onclick="if(event.target===this) closeReviewModal()">
    <div class="modal" style="max-width:780px;">
      <h3 id="rg-title">Educational &amp; A/V Review Gate</h3>
      <div id="rg-video-wrap" style="margin-bottom:12px;"></div>
      <div id="rg-scores" class="kpi-grid" style="grid-template-columns:repeat(5,1fr);margin-bottom:12px;"></div>
      <div id="rg-metrics" class="muted" style="margin-bottom:10px;"></div>
      <div id="rg-findings" style="max-height:180px;overflow-y:auto;margin-bottom:12px;background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:10px;"></div>
      <div class="field">
        <label>Human Sign-off Checklist (required before approving)</label>
        <div id="rg-checks" class="chk-list"></div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 2fr;gap:10px;">
        <div class="field">
          <label for="rg-reviewer">Reviewer</label>
          <input id="rg-reviewer" type="text" placeholder="Your name"/>
        </div>
        <div class="field">
          <label for="rg-note">Review Note</label>
          <input id="rg-note" type="text" placeholder="Fact checks, audio fixes, slide notes..."/>
        </div>
      </div>
      <div id="rg-error" class="muted" style="color:var(--red);"></div>
      <div class="modal-actions">
        <button class="btn" type="button" onclick="closeReviewModal()">Close</button>
        <button id="rg-reject" class="btn" type="button" style="border-color:var(--red);color:var(--red);" onclick="saveReviewModal('changes_requested')">Request Changes</button>
        <button id="rg-approve" class="btn primary" type="button" onclick="saveReviewModal('approved')">Approve Sign-off</button>
      </div>
    </div>
  </div>
  <div id="pane-lectures" class="tab-pane">
  <section class="panel">
    <h2 id="table-title">Lecture Status</h2>
    <div class="controls">
      <input id="search" type="search" placeholder="Search lecture ID, title, JEP (e.g. 512, Loom, JFR)..."/>
      <select id="status-filter">
        <option value="all">All statuses</option>
        <option value="published">Published</option>
        <option value="bundle_ready">Bundle Ready</option>
        <option value="approved">Approved</option>
        <option value="qa_passed">QA Passed</option>
        <option value="review_needed">Review Needed</option>
        <option value="ready_mp4">Ready MP4</option>
        <option value="built">Built (Needs MP4 Render)</option>
        <option value="authored">Authored Only</option>
        <option value="planned">Planned Only</option>
        <option value="shared">Shared / Reused</option>
      </select>
      <select id="stage-filter">
        <option value="all">All stages</option>
        <option value="stable">Stable</option>
        <option value="preview">Preview</option>
        <option value="incubator">Incubator</option>
      </select>
      <span id="match-count" class="muted"></span>
    </div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr>
            <th>Lecture</th><th>Stage / JDK</th><th>Status</th><th>Review Gate</th>
            <th>Media</th><th>Extras</th><th>Duration</th><th>Links</th>
          </tr>
        </thead>
        <tbody id="lecture-rows"></tbody>
      </table>
    </div>
  </section>
  </div>
  <div id="pane-strategy" class="tab-pane">
  <section class="panel">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      <h2 style="margin:0;">Platform Payout &amp; Fee Calculator (India)</h2>
      <span class="muted">Includes real fixed fees ($0.80 Gumroad direct) &amp; India payout rails</span>
    </div>
    <div class="controls">
      <label class="muted">Customer Base <select id="eco-aud" style="min-width:170px;flex:0;">
        <option value="cold_start" selected>Cold start (0 audience)</option>
        <option value="balanced">Balanced (growing)</option>
        <option value="own_audience">Own audience / B2B</option>
      </select></label>
      <label class="muted">List ₹ <input id="eco-price" type="number" min="100" step="50" value="1000" style="width:95px;min-width:0;flex:0;"/></label>
      <label class="muted">Discount % <input id="eco-disc" type="number" min="0" max="95" step="5" value="50" style="width:80px;min-width:0;flex:0;"/></label>
      <label class="muted">Monthly Sales <input id="eco-sales" type="number" min="1" step="5" value="10" style="width:80px;min-width:0;flex:0;"/></label>
      <label class="muted">USD/INR <input id="eco-fx" type="number" min="50" max="150" step="1" value="84" style="width:76px;min-width:0;flex:0;"/></label>
      <span id="eco-summary" class="pill tier"></span>
    </div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr>
            <th>Rank</th><th>Platform &amp; Decision</th><th>How to Publish</th><th>Net / Sale</th>
            <th>Monthly Net</th><th>Break-even</th><th>Payout Rail &amp; Min</th><th>Warnings / Notes</th>
          </tr>
        </thead>
        <tbody id="eco-rows"></tbody>
      </table>
    </div>
  </section>
  </div>
  <div id="pane-guides" class="tab-pane">
  <section class="panel">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      <h2 style="margin:0;">Configuring &amp; Publishing Guide</h2>
      <span class="muted">Live status from <code>C:\\videogen\\.env</code> (secret values are never shown)</span>
    </div>
    <div id="config-guide"></div>
  </section>
  </div>
</main>
<script>
const DATA = {payload};
let activeCourseId = DATA.courses.length ? DATA.courses[0].id : "";

function esc(s) {{
  return String(s ?? "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
}}
function pill(text, cls) {{ return `<span class="pill ${{cls}}">${{esc(text)}}</span>`; }}

function renderCourses() {{
  const el = document.getElementById("courses");
  if (!DATA.courses.length) {{ el.innerHTML = "<p class='muted'>No courses found in config/courses/</p>"; return; }}
  el.innerHTML = DATA.courses.map(c => {{
    const s = c.stats, n = Math.max(s.lectures, 1);
    const pPub = Math.round(100 * s.published / n);
    const pMp4 = Math.round(100 * Math.max(0, s.videos - s.published) / n);
    const pBuilt = Math.round(100 * Math.max(0, s.built - s.videos) / n);
    const links = [];
    if (c.course_index_link) links.push(`<a href="${{esc(c.course_index_link)}}">Course Index</a>`);
    if (c.review_report_link) links.push(`<a href="${{esc(c.review_report_link)}}">Review Report</a>`);
    if (c.review_gate_report_link) links.push(`<a href="${{esc(c.review_gate_report_link)}}">A/V &amp; Learning Gate Report</a>`);
    if (c.udemy_guide_link) links.push(`<a href="${{esc(c.udemy_guide_link)}}">Udemy Upload Guide</a>`);
    if (c.cover_link) links.push(`<a href="${{esc(c.cover_link)}}" target="_blank" rel="noopener noreferrer" style="color:#f5b82e;font-weight:700;">Course Cover (no text)</a>`);
    if (c.promo_video_link) links.push(`<a href="${{esc(c.promo_video_link)}}" target="_blank" rel="noopener noreferrer">Promo Video</a>`);
    if (c.platform_urls) {{
      for (const [pname, purl] of Object.entries(c.platform_urls)) {{
        if (purl && purl.startsWith("http")) {{
          links.push(`<a href="${{esc(purl)}}" target="_blank" rel="noopener noreferrer" style="color:#8fbc6a;font-weight:700;">▶ ${{esc(pname)}} Playlist</a>`);
        }}
      }}
    }}
    const coverThumb = c.cover_link ? `<img src="${{esc(c.cover_link)}}" alt="" style="width:128px;height:72px;object-fit:cover;border-radius:6px;border:1px solid var(--border);float:right;margin:0 0 8px 12px;"/>` : "";
    return `<div class="course-card ${{c.id === activeCourseId ? "active" : ""}}" onclick="selectCourse('${{esc(c.id)}}')">
      ${{coverThumb}}<h3>${{esc(c.title)}}</h3>
      <div class="course-meta">ID: <code>${{esc(c.id)}}</code> · Audience: ${{esc(c.audience)}} · JDK ${{esc(c.jdk_baseline)}}–${{esc(c.jdk_latest)}} · ${{s.lectures}} lectures (${{s.shared_lectures}} reused)</div>
      <div class="bar">
        <div class="seg-pub" style="width:${{pPub}}%"></div>
        <div class="seg-mp4" style="width:${{pMp4}}%"></div>
        <div class="seg-built" style="width:${{pBuilt}}%"></div>
      </div>
      <div class="bar-legend">
        <span>Built: ${{s.built}}/${{s.lectures}} (${{s.slides}} SVGs)</span>
        <span>MP4: ${{s.videos}}/${{s.lectures}}</span>
        <span>Quizzes: ${{s.quizzes}} · Udemy CSVs: ${{s.udemy_csvs}}</span>
        <span>Published: ${{s.published}}/${{s.lectures}}</span>
        <span>Draft: ${{(s.duration_sec / 60).toFixed(1)}} min</span>
      </div>
      <div class="course-links">${{links.join(" · ")}}</div>
    </div>`;
  }}).join("");
}}

function copyCmd(btn) {{
  const code = btn.parentElement.querySelector("code");
  if (!code) return;
  const text = code.textContent || "";
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(() => {{
      const prev = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => btn.textContent = prev, 1400);
    }}).catch(() => {{}});
  }}
}}

function cmdBox(cmd) {{
  return `<div class="cmd-box"><code>${{esc(cmd)}}</code><button class="btn" type="button" onclick="copyCmd(this)">Copy</button></div>`;
}}

function renderConfigGuide() {{
  const wrap = document.getElementById("config-guide");
  if (!wrap) return;
  const platMap = Object.fromEntries((DATA.platforms || []).map(p => [p.name, p]));
  const badge = (name) => {{
    const p = platMap[name];
    const ok = p && p.configured === "yes";
    return pill(ok ? "configured" : "not configured", ok ? "ok" : "off");
  }};
  const c = DATA.courses.find(x => x.id === activeCourseId);
  const cid = c ? c.id : "java-upgrade-25-27";
  const manifestName = cid.replace(/-/g, "_") + ".yaml";
  const baseEnv = `$env:ENV_FILE="C:\\\\videogen\\\\.env"; $env:PYTHONPATH="C:\\\\videogen\\\\app"; C:\\\\videogen\\\\venv\\\\Scripts\\\\python.exe -m videogen course`;

  const guides = [
    {{
      id: "udemy_bundle",
      title: "1. Udemy (ToS-Compliant Bulk Bundle)",
      tier: "bulk_bundle",
      open: true,
      body: `
        <ol>
          <li>Open Udemy Instructor Dashboard &rarr; <strong>New Course</strong>.</li>
          <li>Paste title, subtitle, objectives, and description from <code>C:\\\\videogen\\\\data\\\\bundles\\\\${{esc(cid)}}\\\\udemy\\\\UDEMY_UPLOAD_GUIDE.md</code>. Keep <code>This course contains the use of artificial intelligence</code> as line 1.</li>
          <li>Go to <strong>Curriculum &rarr; Bulk Uploader</strong> and drag all MP4s from <code>udemy\\\\videos\\\\</code>.</li>
          <li>Attach matching SRT captions from <code>udemy\\\\captions\\\\</code> and extras from <code>udemy\\\\resources\\\\</code>.</li>
          <li>Import quiz CSVs from <code>udemy\\\\quizzes\\\\</code> via <strong>Practice Test / Quiz &rarr; Bulk Upload</strong>.</li>
          <li>Verify Udemy shows &ge; 5 lectures and &ge; 30 min video, then click <strong>Submit for Review</strong> and update status above in Portal Progress Tracker.</li>
        </ol>
        ${{cmdBox(`scp -r -i C:\\\\Users\\\\Administrator\\\\.ssh\\\\id_ed25519 vgdeploy@New-Ayush-ANOD.cec.delllabs.net:C:/videogen/data/bundles/${{cid}}/udemy .\\\\udemy-${{cid}}`)}}
      `,
    }},
    {{
      id: "youtube",
      title: "2. YouTube Data API v3 (Auto-runs Daily at 09:00)",
      tier: "api_full",
      open: false,
      body: `
        <p><strong>Required <code>C:\\\\videogen\\\\.env</code> keys:</strong> <code>YOUTUBE_CLIENT_ID</code>, <code>YOUTUBE_CLIENT_SECRET</code>, <code>YOUTUBE_REFRESH_TOKEN</code></p>
        <ul>
          <li>Uses the channel linked to your VM token (currently <code>@graphicdesigner-pl8ld</code>).</li>
          <li>Verify phone number at <code>https://www.youtube.com/verify</code> (after switching to the channel in YouTube Studio) to unlock custom thumbnails and raise daily upload caps.</li>
          <li>On <code>uploadLimitExceeded</code>, uploads pause cleanly and auto-retry at the next daily 09:00 run.</li>
        </ul>
        ${{cmdBox(`Start-ScheduledTask -TaskName course-auto-publish`)}}
      `,
    }},
    {{
      id: "teachable",
      title: "3. Teachable (API v2)",
      tier: "api_full",
      open: false,
      body: `
        <p><strong>Required <code>C:\\\\videogen\\\\.env</code> keys:</strong> <code>TEACHABLE_API_KEY</code>, <code>TEACHABLE_COURSE_ID</code></p>
        <ul>
          <li>Get API key from Teachable Admin &rarr; <strong>Settings &rarr; API</strong>. Create a course shell first and copy its ID from the admin URL.</li>
          <li>Test with <code>--dry-run</code> first, then remove <code>--dry-run</code> to upload.</li>
        </ul>
        ${{cmdBox(`${{baseEnv}} publish --manifest C:\\\\videogen\\\\app\\\\config\\\\courses\\\\${{manifestName}} --library-dir C:\\\\videogen\\\\data\\\\courses\\\\${{cid}} --target teachable --dry-run`)}}
      `,
    }},
    {{
      id: "gumroad",
      title: "4. Gumroad (API v2)",
      tier: "api_full",
      open: false,
      body: `
        <p><strong>Required <code>C:\\\\videogen\\\\.env</code> keys:</strong> <code>GUMROAD_ACCESS_TOKEN</code>, <code>GUMROAD_PRODUCT_ID</code></p>
        <ul>
          <li>Create an application token in Gumroad &rarr; <strong>Settings &rarr; Advanced &rarr; Applications</strong>. Create the product shell first and copy its ID.</li>
        </ul>
        ${{cmdBox(`${{baseEnv}} publish --manifest C:\\\\videogen\\\\app\\\\config\\\\courses\\\\${{manifestName}} --library-dir C:\\\\videogen\\\\data\\\\courses\\\\${{cid}} --target gumroad --dry-run`)}}
      `,
    }},
    {{
      id: "vimeo",
      title: "5. Vimeo + Thinkific (Hybrid API — Order Matters)",
      tier: "api_hybrid",
      open: false,
      body: `
        <p><strong>Required <code>C:\\\\videogen\\\\.env</code> keys:</strong> <code>VIMEO_ACCESS_TOKEN</code> (scopes: <code>upload</code>, <code>create</code>, <code>edit</code>, <code>private</code>) plus <code>THINKIFIC_API_KEY</code>, <code>THINKIFIC_SUBDOMAIN</code>, <code>THINKIFIC_COURSE_ID</code></p>
        <ul>
          <li>Publish <strong>vimeo first</strong> so <code>publish_ledger.json</code> records each Vimeo video ID; <code>thinkific</code> embeds those URLs automatically.</li>
        </ul>
        ${{cmdBox(`${{baseEnv}} publish --manifest C:\\\\videogen\\\\app\\\\config\\\\courses\\\\${{manifestName}} --library-dir C:\\\\videogen\\\\data\\\\courses\\\\${{cid}} --target vimeo,thinkific --dry-run`)}}
      `,
    }},
    {{
      id: "moodle",
      title: "6. Moodle (REST Web Services)",
      tier: "api_full",
      open: false,
      body: `
        <p><strong>Required <code>C:\\\\videogen\\\\.env</code> keys:</strong> <code>MOODLE_BASE_URL</code>, <code>MOODLE_WS_TOKEN</code></p>
        <ul>
          <li>Enable REST protocol in Moodle Admin &rarr; <strong>Server &rarr; Web services &rarr; Manage tokens</strong> with course creation and upload permissions.</li>
        </ul>
        ${{cmdBox(`${{baseEnv}} publish --manifest C:\\\\videogen\\\\app\\\\config\\\\courses\\\\${{manifestName}} --library-dir C:\\\\videogen\\\\data\\\\courses\\\\${{cid}} --target moodle --dry-run`)}}
      `,
    }},
    {{
      id: "automation",
      title: "7. Daily Automation & Review Gate Commands",
      tier: "system",
      open: false,
      body: `
        <p>Verify configured platforms after editing <code>C:\\\\videogen\\\\.env</code>:</p>
        ${{cmdBox(`${{baseEnv}} platforms`)}}
        <p>Re-run deep Audio / Video / Education Review Gate across all 76 videos:</p>
        ${{cmdBox(`${{baseEnv}} review run --all-courses --manifests-dir C:\\\\videogen\\\\app\\\\config\\\\courses --courses-dir C:\\\\videogen\\\\app\\\\courses --library-dir C:\\\\videogen\\\\data\\\\courses --bundles-dir C:\\\\videogen\\\\data\\\\bundles`)}}
        <p>The daily 09:00 publisher uses <code>-Publish auto</code> — any platform whose keys you add to <code>C:\\\\videogen\\\\.env</code> is automatically discovered and uploaded in safe order (<code>vimeo</code> before <code>thinkific</code>), pausing only a rate-limited portal while continuing the others.</p>
        <p>Optional env tuning in <code>C:\\\\videogen\\\\.env</code>: <code>COURSE_YOUTUBE_DAILY_LIMIT=8</code> · <code>COURSE_MAX_UPLOADS_PER_TARGET=20</code> · <code>COURSE_REQUIRE_HUMAN_SIGNOFF=true</code></p>
        ${{cmdBox(`powershell -ExecutionPolicy Bypass -File C:\\\\videogen-src\\\\repo\\\\deploy\\\\windows\\\\install-course-scheduler.ps1 -Publish auto`)}}
      `,
    }},
  ];

  wrap.innerHTML = guides.map(g => `
    <details class="guide-card" ${{g.open ? "open" : ""}}>
      <summary>
        <span>${{esc(g.title)}}</span>
        <span>${{pill(g.tier, "tier")}} ${{g.tier === "system" ? "" : badge(g.id)}}</span>
      </summary>
      <div class="guide-body">${{g.body}}</div>
    </details>
  `).join("");
}}

function switchTab(name) {{
  const valid = ["overview", "portals", "strategy", "lectures", "guides"];
  const tab = valid.includes(name) ? name : "overview";
  document.querySelectorAll(".nav-tab").forEach(btn => {{
    btn.classList.toggle("active", btn.dataset.tab === tab);
  }});
  document.querySelectorAll(".tab-pane").forEach(pane => {{
    pane.classList.toggle("active", pane.id === `pane-${{tab}}`);
  }});
  try {{ window.location.hash = tab; }} catch (_e) {{}}
}}

function renderCourseSwitcher() {{
  const sel = document.getElementById("global-course");
  if (!sel) return;
  sel.innerHTML = DATA.courses.map(c => `<option value="${{esc(c.id)}}" ${{c.id === activeCourseId ? "selected" : ""}}>${{esc(c.id)}}</option>`).join("");
}}

function renderExtraMarketplaces() {{
  const body = document.getElementById("extra-mkt-rows");
  if (!body) return;
  const rows = (DATA.economics && DATA.economics.additional_marketplaces) || [];
  body.innerHTML = rows.map(r => {{
    const cls = r.verdict === "RECOMMENDED_INDIA" ? "ok" : (r.verdict === "SKIP" ? "preview" : (r.verdict === "BACKUP_GLOBAL" ? "tier" : "built"));
    return `<tr>
      <td><strong>${{esc(r.name)}}</strong></td>
      <td class="muted">${{esc(r.region)}}</td>
      <td class="muted">${{esc(r.self_serve)}}</td>
      <td class="muted">${{esc(r.ai_policy)}}</td>
      <td class="muted">${{esc(r.payout)}}</td>
      <td class="muted">${{esc(r.automation)}}</td>
      <td>${{pill(r.verdict.replace(/_/g, " "), cls)}}</td>
    </tr>`;
  }}).join("");
}}

function selectCourse(id) {{
  activeCourseId = id;
  renderCourseSwitcher();
  renderCourses();
  renderPortals();
  renderLectures();
  renderConfigGuide();
}}

const IS_LIVE_SERVER = window.location.protocol === "http:" || window.location.protocol === "https:";
let editingPortal = null;

function portalStatusClass(st) {{
  if (st === "live") return "ok";
  if (st === "blocked") return "preview";
  if (st === "in_progress" || st === "submitted_for_review") return "built";
  if (st === "ready_to_upload") return "tier";
  return "off";
}}

function renderPortals() {{
  const c = DATA.courses.find(x => x.id === activeCourseId);
  const body = document.getElementById("portal-rows");
  const modeEl = document.getElementById("portal-mode");
  if (!c || !body) return;
  document.getElementById("portal-title").textContent = `Portal Progress Tracker — ${{c.title}}`;
  if (modeEl) modeEl.textContent = IS_LIVE_SERVER ? "Live edits saved to portal_progress.json" : "Static view (open via http://127.0.0.1:8090/ to edit)";
  const rows = c.portals || [];
  body.innerHTML = rows.map(r => {{
    const pct = r.total_lectures ? Math.round(100 * r.published_count / r.total_lectures) : 0;
    const chkPct = r.checklist_total ? Math.round(100 * r.checklist_done / r.checklist_total) : 0;
    const errTip = r.last_error ? ` title="${{esc(r.last_error)}}"` : "";
    const noteLine = r.notes ? `<div class="muted">${{esc(r.notes)}}</div>` : "";
    const linkHtml = r.display_url
      ? `<a href="${{esc(r.display_url)}}" target="_blank" rel="noopener noreferrer" style="color:#8fbc6a;font-weight:700;">Open ↗</a>`
      : (r.bundle_path ? `<span class="muted" title="${{esc(r.bundle_path)}}">local bundle</span>` : `<span class="muted">—</span>`);
    const btnHtml = IS_LIVE_SERVER
      ? `<button class="btn" type="button" onclick="openPortalModal('${{esc(c.id)}}','${{esc(r.portal)}}')">Update</button>`
      : `<span class="muted">—</span>`;
    return `<tr>
      <td><strong>${{esc(r.portal)}}</strong></td>
      <td>${{pill(r.tier, "tier")}}</td>
      <td${{errTip}}>${{pill(r.status.replace(/_/g, " "), portalStatusClass(r.status))}}</td>
      <td>${{r.published_count}}/${{r.total_lectures}}${{r.failed_count ? ` <span style="color:var(--red);font-size:11px;">(${{r.failed_count}} fail)</span>` : ""}}<div class="portal-bar"><div style="width:${{pct}}%"></div></div></td>
      <td>${{r.checklist_done}}/${{r.checklist_total}}<div class="portal-bar"><div style="width:${{chkPct}}%;background:var(--cyan);"></div></div></td>
      <td><div${{errTip}}>${{esc(r.next_action)}}</div>${{noteLine}}</td>
      <td>${{linkHtml}}</td>
      <td>${{btnHtml}}</td>
    </tr>`;
  }}).join("") || `<tr><td colspan="8" class="muted">No portals available.</td></tr>`;
}}

function openPortalModal(courseId, portal) {{
  const c = DATA.courses.find(x => x.id === courseId);
  if (!c) return;
  const row = (c.portals || []).find(r => r.portal === portal);
  if (!row) return;
  editingPortal = {{ courseId, portal }};
  document.getElementById("pm-title").textContent = `Update ${{portal}} — ${{courseId}}`;
  const sel = document.getElementById("pm-status");
  const statuses = DATA.portal_statuses || ["not_started","ready_to_upload","in_progress","submitted_for_review","live","blocked","skipped"];
  sel.innerHTML = statuses.map(s => `<option value="${{esc(s)}}">${{esc(s.replace(/_/g, " "))}}</option>`).join("");
  sel.value = row.manual_status || row.status || "not_started";
  document.getElementById("pm-url").value = row.live_url || row.remote_url || "";
  document.getElementById("pm-notes").value = row.notes || "";
  document.getElementById("pm-error").textContent = "";
  const chkWrap = document.getElementById("pm-checks");
  chkWrap.innerHTML = (row.checklist_labels || []).map(item =>
    `<label class="chk-item"><input type="checkbox" data-key="${{esc(item.key)}}" ${{item.done ? "checked" : ""}}/><span>${{esc(item.label)}}</span></label>`
  ).join("");
  document.getElementById("portal-modal").classList.add("open");
}}

function closePortalModal() {{
  document.getElementById("portal-modal").classList.remove("open");
  editingPortal = null;
}}

async function savePortalModal() {{
  if (!editingPortal) return;
  const errEl = document.getElementById("pm-error");
  const saveBtn = document.getElementById("pm-save");
  const checklist = {{}};
  document.querySelectorAll("#pm-checks input[type=checkbox]").forEach(el => {{
    checklist[el.dataset.key] = !!el.checked;
  }});
  const payload = {{
    course_id: editingPortal.courseId,
    portal: editingPortal.portal,
    status: document.getElementById("pm-status").value,
    live_url: document.getElementById("pm-url").value.trim(),
    notes: document.getElementById("pm-notes").value.trim(),
    checklist,
  }};
  saveBtn.disabled = true;
  errEl.textContent = "";
  try {{
    const resp = await fetch("/api/portal-progress", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(payload),
    }});
    const out = await resp.json();
    if (!resp.ok) throw new Error(out.error || `HTTP ${{resp.status}}`);
    const snapResp = await fetch("/api/status");
    const fresh = await snapResp.json();
    DATA.courses = fresh.courses;
    DATA.totals = fresh.totals;
    renderCourses();
    renderPortals();
    renderLectures();
    closePortalModal();
  }} catch (e) {{
    errEl.textContent = String(e.message || e);
  }} finally {{
    saveBtn.disabled = false;
  }}
}}

function renderLectures() {{
  const c = DATA.courses.find(x => x.id === activeCourseId);
  const body = document.getElementById("lecture-rows");
  if (!c) {{ body.innerHTML = ""; return; }}
  document.getElementById("table-title").textContent = `Lecture Status — ${{c.title}}`;
  const q = document.getElementById("search").value.trim().toLowerCase();
  const stFilter = document.getElementById("status-filter").value;
  const sgFilter = document.getElementById("stage-filter").value;

  let shown = 0;
  const htmlRows = [];
  for (const sec of c.sections) {{
    const matched = sec.lectures.filter(l => {{
      if (stFilter === "shared" && !l.is_shared) return false;
      if (stFilter !== "all" && stFilter !== "shared" && l.overall_status !== stFilter) return false;
      if (sgFilter !== "all" && l.feature_stage !== sgFilter) return false;
      if (q) {{
        const hay = `${{l.id}} ${{l.title}} ${{l.jeps.join(" ")}} ${{l.source}}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }}
      return true;
    }});
    if (!matched.length) continue;
    htmlRows.push(`<tr class="sec-row"><td colspan="8">Section ${{sec.index}}: ${{esc(sec.title)}} (${{matched.length}})</td></tr>`);
    for (const l of matched) {{
      shown++;
      const stageCls = l.feature_stage === "preview" ? "preview" : (l.feature_stage === "incubator" ? "incubator" : "ok");
      const stLabel = l.overall_status.replace(/_/g, " ");
      const stCls = (["published", "bundle_ready", "approved", "qa_passed", "ready_mp4"].includes(l.overall_status)) ? "ok" : (l.overall_status === "review_needed" || l.overall_status === "blocked" ? "preview" : (l.overall_status === "built" ? "built" : "off"));
      const revMeta = [];
      if (l.approved_by) revMeta.push(`by ${{esc(l.approved_by)}}`);
      if (l.workflow_errors && l.workflow_errors.length) revMeta.push(`${{l.workflow_errors.length}} error(s)`);
      if (l.workflow_blockers && l.workflow_blockers.length) revMeta.push(`${{l.workflow_blockers.length}} blocker(s)`);
      const revTip = [...(l.workflow_errors || []), ...(l.workflow_blockers || []), ...(l.workflow_warnings || [])].join(" | ");
      const revLine = revMeta.length ? `<div class="muted" title="${{esc(revTip)}}">${{revMeta.join(" · ")}}</div>` : "";
      const sharedTag = l.is_shared ? `<div class="muted">shared: <code>${{esc(l.source)}}</code></div>` : "";
      const media = [
        pill(`${{l.slides}} SVGs`, l.slides ? "ok" : "off"),
        pill(l.has_video ? "MP4" : "no MP4", l.has_video ? "ok" : "off"),
        pill(l.has_srt ? "SRT" : "no SRT", l.has_srt ? "ok" : "off"),
      ].join("");
      const extras = [
        pill(l.has_code ? "code" : "no code", l.has_code ? "ok" : "off"),
        pill(l.has_quiz ? "quiz" : "no quiz", l.has_quiz ? "ok" : "off"),
        l.has_udemy_csv ? pill("CSV", "ok") : "",
        l.has_human_audio ? pill("human wav", "tier") : "",
      ].join("");
      const links = [];
      if (l.links.preview) links.push(`<a href="${{esc(l.links.preview)}}">Preview</a>`);
      if (l.links.notes) links.push(`<a href="${{esc(l.links.notes)}}">Notes</a>`);
      if (l.links.code) links.push(`<a href="${{esc(l.links.code)}}">Code</a>`);
      if (l.links.quiz) links.push(`<a href="${{esc(l.links.quiz)}}">Quiz</a>`);
      if (l.links.srt) links.push(`<a href="${{esc(l.links.srt)}}">SRT</a>`);
      if (l.links.vtt) links.push(`<a href="${{esc(l.links.vtt)}}">VTT</a>`);
      if (l.links.transcript) links.push(`<a href="${{esc(l.links.transcript)}}">TXT</a>`);
      if (l.links.video) links.push(`<a href="${{esc(l.links.video)}}">MP4</a>`);
      if (l.publishes) {{
        for (const [pname, pe] of Object.entries(l.publishes)) {{
          if (pe && pe.status === "published" && pe.url && pe.url.startsWith("http")) {{
            links.push(`<a href="${{esc(pe.url)}}" target="_blank" rel="noopener noreferrer" style="color:#8fbc6a;font-weight:700;">▶ ${{esc(pname)}}</a>`);
          }}
        }}
      }}
      const rg = l.review_gate || {{ verdict: "not_audited", score: 0, human: {{ status: "pending" }} }};
      const rgCls = rg.verdict === "pass" ? "ok" : (rg.verdict === "fail" ? "preview" : (rg.verdict === "needs_attention" ? "built" : "off"));
      const rgLabel = rg.audited ? `${{rg.verdict.replace(/_/g, " ")}} · ${{rg.score}}` : "not audited";
      const hCls = rg.human && rg.human.status === "approved" ? "ok" : (rg.human && rg.human.status === "changes_requested" ? "preview" : "off");
      const rgCell = `${{pill(rgLabel, rgCls)}}<div class="muted">${{pill("human: " + ((rg.human && rg.human.status) || "pending").replace(/_/g, " "), hCls)}}</div>${{rg.audited && IS_LIVE_SERVER ? `<div style="margin-top:3px;"><button class="btn" type="button" onclick="openReviewModal('${{esc(c.id)}}','${{esc(l.id)}}')">Review</button></div>` : ""}}`;
      htmlRows.push(`<tr>
        <td><strong>${{esc(l.id)}}</strong> — ${{esc(l.title)}}${{sharedTag}}</td>
        <td>${{pill(l.feature_stage + " · JDK " + l.jdk, stageCls)}}</td>
        <td>${{pill(stLabel, stCls)}}${{revLine}}</td>
        <td>${{rgCell}}</td>
        <td>${{media}}</td>
        <td>${{extras}}</td>
        <td class="muted">${{(l.est_duration_sec / 60).toFixed(1)}}m</td>
        <td class="assets">${{links.join("") || '<span class="muted">—</span>'}}</td>
      </tr>`);
    }}
  }}
  document.getElementById("match-count").textContent = `${{shown}} lecture(s) shown`;
  body.innerHTML = htmlRows.join("") || `<tr><td colspan="8" class="muted">No lectures match current filters.</td></tr>`;
}}

let editingReview = null;
function openReviewModal(courseId, lectureId) {{
  const c = DATA.courses.find(x => x.id === courseId);
  if (!c) return;
  let lec = null;
  for (const s of c.sections) {{
    lec = s.lectures.find(x => x.id === lectureId);
    if (lec) break;
  }}
  if (!lec || !lec.review_gate) return;
  const rg = lec.review_gate;
  editingReview = {{ courseId, lectureId }};
  document.getElementById("rg-title").textContent = `Review Gate — ${{lec.id}}: ${{lec.title}}`;
  const vw = document.getElementById("rg-video-wrap");
  if (lec.links && lec.links.video) {{
    const track = lec.links.vtt ? `<track kind="captions" srclang="en" label="English" src="${{esc(lec.links.vtt)}}" default/>` : "";
    vw.innerHTML = `<video controls preload="metadata" style="width:100%;max-height:280px;border-radius:8px;background:#000;" src="${{esc(lec.links.video)}}">${{track}}</video>`;
  }} else {{
    vw.innerHTML = `<div class="muted">No MP4 rendered yet.</div>`;
  }}
  const sc = rg.scores || {{}};
  document.getElementById("rg-scores").innerHTML = ["audio","video","education","accuracy","captions"].map(k => {{
    const val = sc[k] ?? 0;
    const cls = val >= 85 ? "ok" : (val >= 65 ? "warn" : "preview");
    return `<div class="kpi ${{cls}}" style="padding:8px 10px;"><div class="kpi-val" style="font-size:18px;">${{val}}</div><div class="kpi-lbl">${{k}}</div></div>`;
  }}).join("");
  const m = rg.metrics || {{}};
  const med = m.media || {{}};
  const asig = med.audio_signals || {{}};
  const vsig = med.video_signals || {{}};
  const parts = [];
  if (med.duration_sec) parts.push(`Duration: ${{med.duration_sec}}s`);
  if (m.speaking_wpm) parts.push(`Pace: ${{m.speaking_wpm}} WPM`);
  if (asig.integrated_lufs != null) parts.push(`Loudness: ${{asig.integrated_lufs}} LUFS`);
  if (asig.true_peak_dbfs != null) parts.push(`Peak: ${{asig.true_peak_dbfs}} dBFS`);
  if (asig.silence_ratio_pct != null) parts.push(`Silence: ${{asig.silence_ratio_pct}}% (max ${{asig.silence_max_sec}}s)`);
  if (vsig.black_ratio_pct != null) parts.push(`Black: ${{vsig.black_ratio_pct}}%`);
  if (m.srt) parts.push(`SRT cues: ${{m.srt.cues}}`);
  if (m.quiz_questions != null) parts.push(`Quiz Qs: ${{m.quiz_questions}}`);
  document.getElementById("rg-metrics").textContent = parts.join(" · ") || "Run review gate CLI for signal metrics.";
  const finds = rg.findings || [];
  document.getElementById("rg-findings").innerHTML = finds.length
    ? finds.map(f => `<div style="margin-bottom:5px;font-size:12px;">${{pill(f.severity, f.severity === "error" ? "preview" : "built")}} <strong>[${{esc(f.category)}}]</strong> ${{esc(f.message)}}</div>`).join("")
    : `<div class="muted" style="color:var(--green);">No automated issues detected!</div>`;
  const defs = DATA.sign_off_checks || [];
  const hchecks = (rg.human && rg.human.checks) || {{}};
  document.getElementById("rg-checks").innerHTML = defs.map(d =>
    `<label class="chk-item"><input type="checkbox" data-rg-key="${{esc(d.key)}}" ${{hchecks[d.key] ? "checked" : ""}}/><span>${{esc(d.label)}}</span></label>`
  ).join("");
  document.getElementById("rg-reviewer").value = (rg.human && rg.human.reviewer) || "";
  document.getElementById("rg-note").value = (rg.human && rg.human.note) || "";
  document.getElementById("rg-error").textContent = "";
  document.getElementById("rg-approve").disabled = rg.verdict === "fail";
  document.getElementById("rg-modal").classList.add("open");
}}
function closeReviewModal() {{
  const vw = document.getElementById("rg-video-wrap");
  if (vw) vw.innerHTML = "";
  document.getElementById("rg-modal").classList.remove("open");
  editingReview = null;
}}
async function saveReviewModal(status) {{
  if (!editingReview) return;
  const errEl = document.getElementById("rg-error");
  const checks = {{}};
  document.querySelectorAll("#rg-checks input[type=checkbox]").forEach(el => {{
    checks[el.dataset.rgKey] = !!el.checked;
  }});
  const payload = {{
    course_id: editingReview.courseId,
    lecture_id: editingReview.lectureId,
    status,
    checks,
    reviewer: document.getElementById("rg-reviewer").value.trim() || "owner",
    note: document.getElementById("rg-note").value.trim(),
  }};
  errEl.textContent = "";
  try {{
    const resp = await fetch("/api/review-gate", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(payload),
    }});
    const out = await resp.json();
    if (!resp.ok) throw new Error(out.error || `HTTP ${{resp.status}}`);
    const snapResp = await fetch("/api/status");
    const fresh = await snapResp.json();
    DATA.courses = fresh.courses;
    DATA.totals = fresh.totals;
    renderCourses();
    renderPortals();
    renderLectures();
    closeReviewModal();
  }} catch (e) {{
    errEl.textContent = String(e.message || e);
  }}
}}

async function refreshEconomics() {{
  const price = Math.max(1, Number(document.getElementById("eco-price")?.value || 1000));
  const disc = Math.min(99, Math.max(0, Number(document.getElementById("eco-disc")?.value || 50)));
  const sales = Math.max(0, Math.round(Number(document.getElementById("eco-sales")?.value || 10)));
  const fx = Math.max(1, Number(document.getElementById("eco-fx")?.value || 84));
  const aud = document.getElementById("eco-aud")?.value || "cold_start";
  if (IS_LIVE_SERVER) {{
    try {{
      const resp = await fetch(`/api/economics?list_price_inr=${{encodeURIComponent(price)}}&discount_pct=${{encodeURIComponent(disc)}}&monthly_sales=${{encodeURIComponent(sales)}}&fx_usd_inr=${{encodeURIComponent(fx)}}&audience_mode=${{encodeURIComponent(aud)}}`);
      if (resp.ok) {{
        renderEconomics(await resp.json());
        return;
      }}
    }} catch (_e) {{}}
  }}
  renderEconomics(DATA.economics);
}}

function renderEconomics(eco) {{
  const body = document.getElementById("eco-rows");
  const sumEl = document.getElementById("eco-summary");
  if (!body || !eco) return;
  if (sumEl) sumEl.textContent = `Buyer pays ₹${{eco.buyer_price_inr}} (~$${{eco.buyer_price_usd}}) · Best: ${{eco.best_overall}}`;
  body.innerHTML = (eco.platforms || []).map(r => {{
    const netCls = r.net_pct >= 85 ? "ok" : (r.net_pct >= 70 ? "built" : "preview");
    const mCls = r.monthly_net_inr >= 0 ? "color:var(--green);font-weight:700;" : "color:var(--red);font-weight:700;";
    const warnHtml = (r.warnings || []).map(w => `<div>${{pill(w, "preview")}}</div>`).join("");
    const minTxt = r.min_payout_usd > 0 ? `Min $${{r.min_payout_usd}} (${{r.sales_to_min_payout}} sales)` : "No min";
    const beTxt = r.monthly_fixed_inr > 0 ? `${{r.breakeven_sales}} sales/mo (₹${{Math.round(r.monthly_fixed_inr)}}/mo)` : "0 (free)";
    const decCls = r.decision === "PUBLISH_NOW" ? "ok" : (r.decision === "SKIP_FOR_NOW" ? "preview" : "built");
    return `<tr>
      <td><strong>#${{r.rank}}</strong></td>
      <td><strong>${{esc(r.label)}}</strong><div>${{pill((r.decision || "").replace(/_/g, " "), decCls)}}</div><div class="muted">Crowd: ${{"★".repeat(r.crowd_score || 0)}}</div></td>
      <td class="muted">${{esc(r.publish_how || "")}}</td>
      <td>${{pill("₹" + r.net_per_sale_inr + " (" + r.net_pct + "%)", netCls)}}<div class="muted">Fee: ₹${{r.fee_inr}} (${{r.fee_pct_effective}}%)</div></td>
      <td style="${{mCls}}">₹${{Math.round(r.monthly_net_inr)}}/mo</td>
      <td class="muted">${{beTxt}}</td>
      <td class="muted">${{esc(r.payout_rail)}}<div>${{minTxt}}</div></td>
      <td>${{warnHtml}}<div class="muted">${{esc(r.decision_reason || r.notes)}}</div></td>
    </tr>`;
  }}).join("");
}}

["eco-aud", "eco-price", "eco-disc", "eco-sales", "eco-fx"].forEach(id => {{
  const el = document.getElementById(id);
  if (el) el.addEventListener("input", refreshEconomics);
  if (el) el.addEventListener("change", refreshEconomics);
}});

document.getElementById("search").addEventListener("input", renderLectures);
document.getElementById("status-filter").addEventListener("change", renderLectures);
document.getElementById("stage-filter").addEventListener("change", renderLectures);
renderCourseSwitcher();
renderCourses();
renderPortals();
renderExtraMarketplaces();
renderEconomics(DATA.economics);
renderLectures();
renderConfigGuide();
if (window.location.hash) {{ switchTab(window.location.hash.slice(1)); }}
</script>
</body>
</html>
"""


def write_dashboard(
    *,
    manifests_dir: Path = Path("config/courses"),
    courses_dir: Path = Path("courses"),
    library_root: Path = Path("data/courses"),
    bundles_dir: Path = Path("data/bundles"),
    out_html: Path | None = None,
    out_json: Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Write static `dashboard.html` and `dashboard_status.json`."""
    html_path = out_html or (library_root / "dashboard.html")
    json_path = out_json or (library_root / "dashboard_status.json")
    snapshot = collect_status(
        manifests_dir=manifests_dir,
        courses_dir=courses_dir,
        library_root=library_root,
        bundles_dir=bundles_dir,
        link_base=html_path.parent,
    )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_dashboard_html(snapshot), encoding="utf-8")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    return html_path, json_path, snapshot


def _safe_resolve(rel_path: str, allowed_roots: tuple[Path, ...]) -> Path | None:
    clean = unquote(rel_path).lstrip("/")
    if ".." in Path(clean).parts:
        return None
    for root in allowed_roots:
        resolved_root = root.resolve()
        candidate = (resolved_root / clean).resolve()
        try:
            candidate.relative_to(resolved_root)
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    return None


def serve_dashboard(
    *,
    host: str = "127.0.0.1",
    port: int = 8090,
    manifests_dir: Path = Path("config/courses"),
    courses_dir: Path = Path("courses"),
    library_root: Path = Path("data/courses"),
    bundles_dir: Path = Path("data/bundles"),
) -> ThreadingHTTPServer:
    """Create a read-only ThreadingHTTPServer for live Course Studio status & previews."""
    data_root = library_root.parent.resolve()
    allowed = (library_root.resolve(), bundles_dir.resolve(), data_root)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/dashboard", "/dashboard.html"):
                snap = collect_status(
                    manifests_dir=manifests_dir,
                    courses_dir=courses_dir,
                    library_root=library_root,
                    bundles_dir=bundles_dir,
                    link_base=library_root,
                )
                return self._send(200, render_dashboard_html(snap).encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/status":
                snap = collect_status(
                    manifests_dir=manifests_dir,
                    courses_dir=courses_dir,
                    library_root=library_root,
                    bundles_dir=bundles_dir,
                    link_base=library_root,
                )
                return self._send(200, json.dumps(snap, indent=2).encode("utf-8"), "application/json; charset=utf-8")
            if path == "/api/portals":
                snap = collect_status(
                    manifests_dir=manifests_dir,
                    courses_dir=courses_dir,
                    library_root=library_root,
                    bundles_dir=bundles_dir,
                    link_base=library_root,
                )
                out = {
                    "generated_at": snap["generated_at"],
                    "portal_statuses": snap["portal_statuses"],
                    "courses": [
                        {"id": c["id"], "title": c["title"], "portals": c.get("portals", [])}
                        for c in snap["courses"]
                    ],
                }
                return self._send(200, json.dumps(out, indent=2).encode("utf-8"), "application/json; charset=utf-8")
            if path == "/api/economics":
                qs = parse_qs(urlparse(self.path).query)
                def _qf(key: str, default: float) -> float:
                    try:
                        return float((qs.get(key) or [default])[0])
                    except (ValueError, TypeError):
                        return default
                eco = calculate_economics(
                    list_price_inr=_qf("list_price_inr", 1000.0),
                    discount_pct=_qf("discount_pct", 50.0),
                    monthly_sales=int(_qf("monthly_sales", 10)),
                    fx_usd_inr=_qf("fx_usd_inr", 84.0),
                    country=(qs.get("country") or ["IN"])[0],
                    audience_mode=(qs.get("audience_mode") or ["cold_start"])[0],
                )
                return self._send(200, json.dumps(eco, indent=2).encode("utf-8"), "application/json; charset=utf-8")
            if path == "/api/review-gate":
                snap = collect_status(
                    manifests_dir=manifests_dir,
                    courses_dir=courses_dir,
                    library_root=library_root,
                    bundles_dir=bundles_dir,
                    link_base=library_root,
                )
                out = {
                    "generated_at": snap["generated_at"],
                    "courses": [
                        {
                            "id": c["id"],
                            "title": c["title"],
                            "summary": c.get("review_gate_summary", {}),
                            "lectures": [
                                {"id": l["id"], "title": l["title"], "review_gate": l.get("review_gate", {})}
                                for s in c["sections"] for l in s["lectures"]
                            ],
                        }
                        for c in snap["courses"]
                    ],
                }
                return self._send(200, json.dumps(out, indent=2).encode("utf-8"), "application/json; charset=utf-8")
            if path.startswith("/bundles/"):
                target = _safe_resolve(path[len("/bundles/"):], (bundles_dir.resolve(),))
            else:
                target = _safe_resolve(path, allowed)
            if target is None:
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            ctype = "text/vtt; charset=utf-8" if target.suffix.lower() == ".vtt" else (mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            data = target.read_bytes()
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and ctype.startswith("video/"):
                try:
                    start_s, end_s = rng[len("bytes="):].split("-", 1)
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else len(data) - 1
                    end = min(end, len(data) - 1)
                    if 0 <= start <= end < len(data):
                        chunk = data[start:end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                except ValueError:
                    pass
            return self._send(200, data, ctype)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path not in ("/api/portal-progress", "/api/review-gate"):
                return self._send(404, json.dumps({"error": "Not found"}).encode("utf-8"), "application/json; charset=utf-8")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._send(400, json.dumps({"error": "Invalid Content-Length"}).encode("utf-8"), "application/json; charset=utf-8")
            if length <= 0 or length > 16384:
                return self._send(400, json.dumps({"error": "Body size out of range"}).encode("utf-8"), "application/json; charset=utf-8")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                course_id = str(body.get("course_id", "")).strip()
                valid_courses = {load_manifest(mf).id for mf in manifests_dir.glob("*.yaml")} if manifests_dir.is_dir() else set()
                if course_id not in valid_courses:
                    raise ValueError(f"Unknown course_id: {course_id}")
                if path == "/api/review-gate":
                    lecture_id = str(body.get("lecture_id", "")).strip()
                    rg_store = ReviewGateStore.load(library_root / course_id / "review_gate.json", course_id=course_id)
                    checks = body.get("checks")
                    if checks is not None and not isinstance(checks, dict):
                        raise ValueError("checks must be an object")
                    updated = rg_store.set_human_signoff(
                        lecture_id,
                        status=str(body.get("status", "pending")),
                        checks=checks,
                        reviewer=str(body.get("reviewer", "owner")),
                        note=str(body.get("note", "")),
                    )
                else:
                    portal = str(body.get("portal", "")).strip()
                    if portal not in PUBLISHERS:
                        raise ValueError(f"Unknown portal: {portal}")
                    store = PortalProgressStore.load(library_root / "portal_progress.json")
                    checklist = body.get("checklist")
                    if checklist is not None and not isinstance(checklist, dict):
                        raise ValueError("checklist must be an object")
                    updated = store.update(
                        course_id,
                        portal,
                        status=body.get("status"),
                        live_url=body.get("live_url"),
                        notes=body.get("notes"),
                        checklist=checklist,
                    )
                write_dashboard(
                    manifests_dir=manifests_dir,
                    courses_dir=courses_dir,
                    library_root=library_root,
                    bundles_dir=bundles_dir,
                )
                return self._send(200, json.dumps({"ok": True, "entry": updated}).encode("utf-8"), "application/json; charset=utf-8")
            except (ValueError, KeyError) as exc:
                return self._send(400, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json; charset=utf-8")
            except Exception as exc:
                return self._send(500, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json; charset=utf-8")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), Handler)
