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
from urllib.parse import unquote, urlparse

from .manifest import load_manifest, resolve_artifact
from .publishers import list_publishers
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
    }

    manifest_files = sorted(manifests_dir.glob("*.yaml")) if manifests_dir.is_dir() else []
    for mf in manifest_files:
        course = load_manifest(mf)
        course_lib = library_root / course.id
        ledger = PublishLedger.load(course_lib / "publish_ledger.json")
        wf_store = WorkflowStore.load(course_lib / "workflow_state.json", course_id=course.id)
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
        platform_urls: dict[str, str] = {}
        for p in platforms:
            cref = ledger.get_course_ref(course.id, p["name"])
            if cref and cref.get("url"):
                platform_urls[p["name"]] = str(cref["url"])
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
                        "video": _rel_link(art.video, base) if has_video and art.video else "",
                    },
                    "publishes": pub_entries,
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
            "course_index_link": _rel_link(course_lib / "index.html", base) if (course_lib / "index.html").is_file() else "",
            "stats": c_stats,
            "platform_counts": platform_counts,
            "platform_urls": platform_urls,
            "sections": sections_out,
        })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "totals": totals,
        "platforms": platforms,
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
        _card("Platforms Ready", f"{configured_count}/{total_platforms}", f"{totals['published']} published lectures"),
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
  .kpi.ok {{ border-color:var(--green); }} .kpi.warn {{ border-color:var(--accent); }}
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
</style>
</head>
<body>
<header>
  <div>
    <h1>Course Studio Dashboard</h1>
    <div class="sub">Generated: {esc(snapshot["generated_at"])} · Read-only local status view (no secrets exposed)</div>
  </div>
  <div class="sub">Courses: {totals["courses"]} · Lectures: {totals["lectures"]} · Slides: {totals["slides"]}</div>
</header>
<main>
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
            <th>Lecture</th><th>Stage / JDK</th><th>Status</th>
            <th>Media</th><th>Extras</th><th>Duration</th><th>Links</th>
          </tr>
        </thead>
        <tbody id="lecture-rows"></tbody>
      </table>
    </div>
  </section>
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
    if (c.udemy_guide_link) links.push(`<a href="${{esc(c.udemy_guide_link)}}">Udemy Upload Guide</a>`);
    if (c.platform_urls) {{
      for (const [pname, purl] of Object.entries(c.platform_urls)) {{
        if (purl && purl.startsWith("http")) {{
          links.push(`<a href="${{esc(purl)}}" target="_blank" rel="noopener noreferrer" style="color:#8fbc6a;font-weight:700;">▶ ${{esc(pname)}} Playlist</a>`);
        }}
      }}
    }}
    return `<div class="course-card ${{c.id === activeCourseId ? "active" : ""}}" onclick="selectCourse('${{esc(c.id)}}')">
      <h3>${{esc(c.title)}}</h3>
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

function selectCourse(id) {{
  activeCourseId = id;
  renderCourses();
  renderLectures();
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
    htmlRows.push(`<tr class="sec-row"><td colspan="7">Section ${{sec.index}}: ${{esc(sec.title)}} (${{matched.length}})</td></tr>`);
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
      if (l.links.video) links.push(`<a href="${{esc(l.links.video)}}">MP4</a>`);
      if (l.publishes) {{
        for (const [pname, pe] of Object.entries(l.publishes)) {{
          if (pe && pe.status === "published" && pe.url && pe.url.startsWith("http")) {{
            links.push(`<a href="${{esc(pe.url)}}" target="_blank" rel="noopener noreferrer" style="color:#8fbc6a;font-weight:700;">▶ ${{esc(pname)}}</a>`);
          }}
        }}
      }}
      htmlRows.push(`<tr>
        <td><strong>${{esc(l.id)}}</strong> — ${{esc(l.title)}}${{sharedTag}}</td>
        <td>${{pill(l.feature_stage + " · JDK " + l.jdk, stageCls)}}</td>
        <td>${{pill(stLabel, stCls)}}${{revLine}}</td>
        <td>${{media}}</td>
        <td>${{extras}}</td>
        <td class="muted">${{(l.est_duration_sec / 60).toFixed(1)}}m</td>
        <td class="assets">${{links.join("") || '<span class="muted">—</span>'}}</td>
      </tr>`);
    }}
  }}
  document.getElementById("match-count").textContent = `${{shown}} lecture(s) shown`;
  body.innerHTML = htmlRows.join("") || `<tr><td colspan="7" class="muted">No lectures match current filters.</td></tr>`;
}}

document.getElementById("search").addEventListener("input", renderLectures);
document.getElementById("status-filter").addEventListener("change", renderLectures);
document.getElementById("stage-filter").addEventListener("change", renderLectures);
renderCourses();
renderLectures();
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
            if path.startswith("/bundles/"):
                target = _safe_resolve(path[len("/bundles/"):], (bundles_dir.resolve(),))
            else:
                target = _safe_resolve(path, allowed)
            if target is None:
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return self._send(200, target.read_bytes(), ctype)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), Handler)
