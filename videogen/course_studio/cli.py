"""CLI subcommands for Course Studio (`videogen course ...`)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .coderunner import run_java_file
from .dashboard import collect_status, serve_dashboard, write_dashboard
from .economics import calculate_economics
from .manifest import load_manifest, resolve_artifact
from .portals import PORTAL_STATUSES, PortalProgressStore
from .pronunciation import normalize_for_tts
from .publishers import CourseRemoteRef, artifact_fingerprint, get_publisher, list_publishers
from .qa import check_course, check_lecture
from .renderer import build_lecture_package, render_course_index
from .review_gate import ReviewGateStore, SIGN_OFF_CHECKS, run_course_review_gate
from .state import PublishLedger
from .storyboard import load_storyboard
from .tts import synthesize_lecture_audio
from .workflow import (
    WorkflowStore,
    approve_lecture,
    parse_upload_caps,
    reject_lecture,
    resolve_publish_targets,
    run_course_pipeline,
)


def _default_library_dir(course_id: str) -> Path:
    return Path("data/courses") / course_id


def _default_ledger_path(course_id: str) -> Path:
    return Path("data/courses") / course_id / "publish_ledger.json"


def _cmd_list(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    lib_dir = Path(a.library_dir) if a.library_dir else _default_library_dir(course.id)
    print(f"{course.title} ({course.id})")
    print(f"JDK baseline: {course.jdk_baseline} | Latest: {course.jdk_latest} | AI disclosure: {'ON' if course.ai_assisted else 'OFF'}")
    total_min = sum(l.duration_target_sec for l in course.all_lectures()) // 60
    print(f"Sections: {len(course.sections)} | Lectures: {len(course.all_lectures())} | Planned: ~{total_min} min\n")
    for sec in course.sections:
        print(f"Section {sec.index}: {sec.title}")
        for lec in sec.lectures:
            art = resolve_artifact(lec, lib_dir)
            state = "READY" if not art.missing_required() else "MISSING"
            preview = " [PREVIEW]" if lec.preview_free else ""
            print(f"  {lec.id} ({state}) {lec.title} [{lec.stage_badge}]{preview}")


def _cmd_platforms(_: argparse.Namespace) -> None:
    rows = list_publishers()
    print(f"{'PLATFORM':<16} {'TIER':<14} {'CONFIGURED'}")
    for r in rows:
        print(f"{r['name']:<16} {r['tier']:<14} {r['configured']}")


def _cmd_qa(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    lib_dir = Path(a.library_dir) if a.library_dir else _default_library_dir(course.id)
    lectures = [course.get_lecture(a.lecture)] if a.lecture else course.all_lectures()
    artifacts = [resolve_artifact(lec, lib_dir) for lec in lectures]

    c_report = check_course(course, artifacts)
    print(f"COURSE {c_report.target}: {'OK' if c_report.ok else 'FAILED'} | {json.dumps(c_report.metadata)}")
    for e in c_report.errors:
        print(f"  ERROR: {e}")
    for w in c_report.warnings:
        print(f"  WARN:  {w}")

    ok = c_report.ok
    if a.strict_lectures or a.lecture:
        for art in artifacts:
            rep = check_lecture(art, run_ffprobe=not a.skip_ffprobe)
            status = "OK" if rep.ok else "FAILED"
            print(f"LECTURE {rep.target}: {status}")
            for e in rep.errors:
                print(f"  ERROR: {e}")
            for w in rep.warnings:
                print(f"  WARN:  {w}")
            ok = ok and rep.ok
    sys.exit(0 if ok else 1)


def _cmd_build(a: argparse.Namespace) -> None:
    sb = load_storyboard(a.storyboard)
    course = load_manifest(a.manifest) if a.manifest else None
    course_id = course.id if course else "default"
    out_dir = Path(a.output_dir) if a.output_dir else _default_library_dir(course_id) / sb.lecture_id
    src_dir = Path(a.storyboard).resolve().parent
    code_dir = Path(a.code_dir) if a.code_dir else (src_dir / "code" if (src_dir / "code").is_dir() else None)
    quiz_json = Path(a.quiz) if a.quiz else (src_dir / "quiz.json" if (src_dir / "quiz.json").is_file() else None)
    human_override = out_dir / "narration.wav"
    if not human_override.is_file() and (src_dir / "narration.wav").is_file():
        human_override = src_dir / "narration.wav"
    segments = synthesize_lecture_audio(
        sb,
        out_dir,
        provider=a.tts_provider,
        human_override=human_override if human_override.is_file() else None,
    )
    res = build_lecture_package(sb, out_dir, code_dir=code_dir, quiz_json=quiz_json, segments=segments)
    print(f"BUILT {res.lecture_id} -> {res.output_dir}")
    print(f"  slides:      {len(list(res.slides_dir.glob('*.svg')))} SVG (1920x1080)")
    print(f"  preview:     {res.preview_html}")
    print(f"  captions:    {res.captions_srt}")
    print(f"  notes:       {res.notes_md}")
    print(f"  thumbnail:   {res.thumbnail_svg}")
    print(f"  render.sh:   {res.render_script}")
    if res.code_zip:
        print(f"  code.zip:    {res.code_zip}")
    print(f"  est. length: {res.total_duration_sec / 60:.1f} min")


def _cmd_build_course(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    courses_root = Path(a.courses_dir)
    lib_dir = Path(a.library_dir) if a.library_dir else _default_library_dir(course.id)
    section_filter = {s.strip() for s in a.section.split(",") if s.strip()} if a.section else None

    built = 0
    rendered = 0
    skipped_render = 0
    failed = 0
    total_slides = 0
    total_sec = 0.0
    index_sections: list[tuple[int, str, list[dict[str, object]]]] = []

    for sec in course.sections:
        if section_filter and sec.id not in section_filter:
            continue
        sec_items: list[dict[str, object]] = []
        for lec in sec.lectures:
            src_course = lec.source_course or course.id
            src_lec = lec.source_lecture or lec.id
            src_dir = courses_root / src_course / src_lec
            sb_path = src_dir / "storyboard.json"
            if not sb_path.is_file():
                print(f"[{lec.id}] MISSING storyboard: {sb_path}")
                failed += 1
                continue
            sb = load_storyboard(sb_path)
            out_dir = lib_dir / lec.id
            code_dir = src_dir / "code" if (src_dir / "code").is_dir() else None
            quiz_json = src_dir / "quiz.json" if (src_dir / "quiz.json").is_file() else None
            human_override = out_dir / "narration.wav"
            if not human_override.is_file() and (src_dir / "narration.wav").is_file():
                human_override = src_dir / "narration.wav"

            segs = synthesize_lecture_audio(
                sb,
                out_dir,
                provider=a.tts_provider,
                human_override=human_override if human_override.is_file() else None,
            )
            res = build_lecture_package(sb, out_dir, code_dir=code_dir, quiz_json=quiz_json, segments=segs)
            n_slides = len(list(res.slides_dir.glob("*.svg")))
            built += 1
            total_slides += n_slides
            total_sec += res.total_duration_sec

            video_mp4 = out_dir / "video_1080p.mp4"
            if a.render:
                if video_mp4.is_file() and not a.force:
                    skipped_render += 1
                else:
                    proc = subprocess.run(["bash", str(res.render_script)], check=False)
                    if proc.returncode == 0:
                        rendered += 1
                    else:
                        failed += 1
                        print(f"[{lec.id}] RENDER FAILED (exit {proc.returncode})")

            sec_items.append({
                "id": lec.id,
                "title": lec.title,
                "badge": lec.stage_badge,
                "stage": lec.feature_stage,
                "slides": n_slides,
                "duration_sec": res.total_duration_sec,
                "has_code": bool(res.code_zip),
                "has_quiz": bool(quiz_json),
                "has_video": video_mp4.is_file(),
                "source": f"{src_course}/{src_lec}" if (lec.source_course or lec.source_lecture) else "",
            })
        index_sections.append((sec.index, sec.title, sec_items))

    index_path = render_course_index(course.title, index_sections, lib_dir / "index.html")
    print(
        f"COURSE BUILD {course.id}: built={built} slides={total_slides} "
        f"est_min={total_sec / 60:.1f} rendered={rendered} skipped={skipped_render} failed={failed}"
    )
    print(f"  index: {index_path}")

    if a.publish:
        pub_args = argparse.Namespace(
            manifest=a.manifest,
            library_dir=str(lib_dir),
            ledger=a.ledger,
            target=a.publish,
            lecture=None,
            dry_run=a.dry_run,
            force=a.force,
            sync_structure=False,
        )
        _cmd_publish(pub_args)
    else:
        sys.exit(1 if failed else 0)


def _cmd_automate(a: argparse.Namespace) -> None:
    if a.all_courses:
        manifests = sorted(Path(a.manifests_dir).glob("*.yaml"))
    else:
        manifests = [Path(a.manifest)]
    if not manifests:
        raise RuntimeError("No course manifests found to automate")
    section_filter = {s.strip() for s in a.section.split(",") if s.strip()} if a.section else None
    raw_targets = [t.strip() for t in a.publish.split(",") if t.strip()] if a.publish else None
    publish_targets = resolve_publish_targets(raw_targets) if raw_targets else None
    if publish_targets:
        print(f"AUTO PUBLISH TARGETS: {', '.join(publish_targets)}", flush=True)
    require_human = bool(a.require_human_signoff) or os.getenv("COURSE_REQUIRE_HUMAN_SIGNOFF", "").strip().lower() in ("1", "true", "yes")
    upload_caps = parse_upload_caps(a.max_uploads or "")
    if upload_caps:
        print(f"UPLOAD CAPS PER RUN: {json.dumps(upload_caps)}", flush=True)
    halted_targets: set[str] = set()
    upload_counts: dict[str, int] = {}

    for mf in manifests:
        summary = run_course_pipeline(
            mf,
            courses_dir=Path(a.courses_dir),
            library_root=Path(a.library_dir),
            bundles_dir=Path(a.bundles_dir),
            tts_provider=a.tts_provider,
            render=a.render,
            auto_approve=a.auto_approve,
            publish_targets=publish_targets,
            dry_run=a.dry_run,
            force=a.force,
            section_filter=section_filter,
            lecture_filter=a.lecture,
            require_human_signoff=require_human,
            halted_targets=halted_targets,
            upload_counts=upload_counts,
            max_uploads_per_target=upload_caps,
        )
        print(f"AUTOMATE {summary['course_id']}: qa={'OK' if summary['course_qa_ok'] else 'WARN'} counts={json.dumps(summary['counts'])}")
        print(f"  review_report:  {summary['review_report']}")
        print(f"  workflow_state: {summary['workflow_state']}")
    if upload_counts:
        print(f"TOTAL UPLOADED THIS RUN: {json.dumps(upload_counts)}", flush=True)
    if halted_targets:
        print(f"PAUSED TARGETS (will retry next run): {', '.join(sorted(halted_targets))}", flush=True)

    html_path, json_path, snap = write_dashboard(
        manifests_dir=Path(a.manifests_dir),
        courses_dir=Path(a.courses_dir),
        library_root=Path(a.library_dir),
        bundles_dir=Path(a.bundles_dir),
    )
    print(f"DASHBOARD UPDATED -> {html_path} ({snap['totals']['courses']} courses, {snap['totals']['lectures']} lectures)")
    print(f"STATUS JSON       -> {json_path}")


def _cmd_approve(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    store = WorkflowStore.load(Path(a.library_dir) / course.id / "workflow_state.json", course_id=course.id)
    targets = [l.id for l in course.all_lectures()] if a.all_clean else [a.lecture]
    approved = 0
    for lid in targets:
        if not lid:
            continue
        entry = store.get(lid)
        if not entry or entry.get("errors"):
            continue
        if a.all_clean and entry.get("status") not in ("built", "qa_passed"):
            continue
        approve_lecture(store, lid, reviewer=a.reviewer, note=a.note)
        print(f"APPROVED {lid} (by {a.reviewer})")
        approved += 1
    print(f"TOTAL APPROVED: {approved}")
    write_dashboard(library_root=Path(a.library_dir))


def _cmd_reject(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    store = WorkflowStore.load(Path(a.library_dir) / course.id / "workflow_state.json", course_id=course.id)
    reject_lecture(store, a.lecture, reviewer=a.reviewer, note=a.note)
    print(f"MARKED review_needed: {a.lecture} ({a.note})")
    write_dashboard(library_root=Path(a.library_dir))


def _cmd_dashboard(a: argparse.Namespace) -> None:
    manifests_dir = Path(a.manifests_dir)
    courses_dir = Path(a.courses_dir)
    library_root = Path(a.library_dir)
    bundles_dir = Path(a.bundles_dir)
    out_html = Path(a.out) if a.out else None
    html_path, json_path, snap = write_dashboard(
        manifests_dir=manifests_dir,
        courses_dir=courses_dir,
        library_root=library_root,
        bundles_dir=bundles_dir,
        out_html=out_html,
    )
    t = snap["totals"]
    print(f"DASHBOARD WRITTEN -> {html_path} ({t['courses']} courses, {t['lectures']} lectures, {t['slides']} SVGs, {t['videos']} MP4s)")
    print(f"STATUS JSON       -> {json_path}")
    if a.write_only:
        return
    server = serve_dashboard(
        host=a.host,
        port=a.port,
        manifests_dir=manifests_dir,
        courses_dir=courses_dir,
        library_root=library_root,
        bundles_dir=bundles_dir,
    )
    print(f"SERVING LIVE      -> http://{server.server_address[0]}:{server.server_address[1]}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


def _cmd_tts_preview(a: argparse.Namespace) -> None:
    print(normalize_for_tts(a.text))


def _cmd_run_java(a: argparse.Namespace) -> None:
    res = run_java_file(
        Path(a.file),
        jdk=a.jdk,
        preview=a.preview,
        add_modules=tuple(x.strip() for x in a.add_modules.split(",") if x.strip()) if a.add_modules else (),
        use_docker=True if a.docker else (False if a.local else None),
    )
    print(f"[{res.jdk_image}] exit={res.returncode}")
    if res.stdout:
        print(res.stdout, end="")
    if res.stderr:
        print(res.stderr, end="", file=sys.stderr)
    sys.exit(res.returncode)


def _cmd_review(a: argparse.Namespace) -> None:
    library_root = Path(a.library_dir)
    if a.review_cmd == "run":
        manifests = sorted(Path(a.manifests_dir).glob("*.yaml")) if a.all_courses else [Path(a.manifest)]
        if not manifests:
            raise RuntimeError("No course manifests found to review")
        total_fail = 0
        for mf in manifests:
            res = run_course_review_gate(
                mf,
                courses_dir=Path(a.courses_dir),
                library_root=library_root,
                run_signals=not a.no_signals,
                lecture_filter=a.lecture,
            )
            vc = res["verdict_counts"]
            total_fail += vc.get("fail", 0)
            print(
                f"REVIEW GATE {res['course_id']}: avg={res['avg_score']}/100 "
                f"pass={vc.get('pass', 0)} attn={vc.get('needs_attention', 0)} fail={vc.get('fail', 0)}"
            )
            print(f"  report: {res['review_gate_report']}")
        write_dashboard(
            manifests_dir=Path(a.manifests_dir),
            courses_dir=Path(a.courses_dir),
            library_root=library_root,
            bundles_dir=Path(a.bundles_dir),
        )
        if a.strict and total_fail > 0:
            sys.exit(1)
        return
    store = ReviewGateStore.load(library_root / a.course / "review_gate.json", course_id=a.course)
    if a.review_cmd == "approve":
        checks = {k: True for k, _ in SIGN_OFF_CHECKS}
        entry = store.set_human_signoff(a.lecture, status="approved", checks=checks, reviewer=a.reviewer, note=a.note)
        print(f"SIGN-OFF APPROVED {a.course}/{a.lecture} (by {entry['human']['reviewer']})")
    else:
        entry = store.set_human_signoff(a.lecture, status="changes_requested", reviewer=a.reviewer, note=a.note)
        print(f"SIGN-OFF CHANGES REQUESTED {a.course}/{a.lecture} ({a.note})")
    write_dashboard(
        manifests_dir=Path(a.manifests_dir),
        courses_dir=Path(a.courses_dir),
        library_root=library_root,
        bundles_dir=Path(a.bundles_dir),
    )


def _cmd_economics(a: argparse.Namespace) -> None:
    eco = calculate_economics(
        list_price_inr=a.price_inr,
        discount_pct=a.discount,
        monthly_sales=a.monthly_sales,
        fx_usd_inr=a.fx,
        country=a.country,
        audience_mode=a.audience,
    )
    print(f"PAYOUT & PUBLISH DECISION — List ₹{eco['list_price_inr']:.0f} @ {eco['discount_pct']:.0f}% off = ₹{eco['buyer_price_inr']:.0f} (~${eco['buyer_price_usd']:.2f}) | {eco['monthly_sales']} sales/mo | Audience={eco['audience_mode']} | Country={eco['country']}\n")
    print(f"{'#':<3} {'PLATFORM':<32} {'DECISION':<15} {'NET/SALE':<16} {'MO NET':<10} {'HOW / WARNING'}")
    for r in eco["platforms"]:
        info = "; ".join(r["warnings"]) if r["warnings"] else r["publish_how"]
        print(
            f"{r['rank']:<3} {r['label']:<32} {r['decision']:<15} "
            f"₹{r['net_per_sale_inr']:.0f} ({r['net_pct']:.1f}%){'':<2} "
            f"₹{r['monthly_net_inr']:.0f}{'':<3} {info}"
        )
    print(f"\nTRAFFIC FUNNEL: {eco['traffic_funnel']}")


def _cmd_portal(a: argparse.Namespace) -> None:
    library_root = Path(a.library_dir)
    if a.portal_cmd == "list":
        snap = collect_status(
            manifests_dir=Path(a.manifests_dir),
            courses_dir=Path(a.courses_dir),
            library_root=library_root,
            bundles_dir=Path(a.bundles_dir),
        )
        print(f"{'COURSE':<22} {'PORTAL':<14} {'STATUS':<22} {'UPLOADS':<9} {'CHECKS':<7} {'NEXT ACTION'}")
        for c in snap["courses"]:
            for r in c.get("portals", []):
                print(
                    f"{c['id']:<22} {r['portal']:<14} {r['status']:<22} "
                    f"{r['published_count']}/{r['total_lectures']:<7} "
                    f"{r['checklist_done']}/{r['checklist_total']:<5} {r['next_action']}"
                )
        return
    store = PortalProgressStore.load(library_root / "portal_progress.json")
    checks = [x.strip() for x in a.check.split(",") if x.strip()] if a.check else None
    unchecks = [x.strip() for x in a.uncheck.split(",") if x.strip()] if a.uncheck else None
    updated = store.update(
        a.course,
        a.portal,
        status=a.status,
        live_url=a.url,
        notes=a.note,
        check=checks,
        uncheck=unchecks,
    )
    print(f"UPDATED {a.course} / {a.portal} -> {json.dumps(updated)}")
    write_dashboard(
        manifests_dir=Path(a.manifests_dir),
        courses_dir=Path(a.courses_dir),
        library_root=library_root,
        bundles_dir=Path(a.bundles_dir),
    )


def _cmd_publish(a: argparse.Namespace) -> None:
    course = load_manifest(a.manifest)
    lib_dir = Path(a.library_dir) if a.library_dir else _default_library_dir(course.id)
    ledger = PublishLedger.load(Path(a.ledger) if a.ledger else (lib_dir / "publish_ledger.json"))
    targets = [t.strip() for t in a.target.split(",") if t.strip()] if a.target else list(course.targets)
    lectures = [course.get_lecture(a.lecture)] if a.lecture else course.all_lectures()

    had_failure = False
    for target in targets:
        pub = get_publisher(target)
        if not a.dry_run and not pub.configured():
            print(f"[{target}] SKIPPED (not configured)")
            continue
        existing_ref = ledger.get_course_ref(course.id, target)
        if existing_ref and not a.sync_structure:
            remote = CourseRemoteRef.from_dict(target, course.id, existing_ref)
        else:
            remote = pub.sync_course_structure(course, dry_run=a.dry_run)
            if not a.dry_run:
                ledger.set_course_ref(course.id, target, remote.to_dict())
                ledger.save()
        print(f"[{target}] course ref -> {remote.remote_course_id}")

        for lec in lectures:
            art = resolve_artifact(lec, lib_dir)
            if art.missing_required() and not (target == "thinkific" and a.dry_run):
                if a.lecture:
                    print(f"[{target}] {lec.id}: ERROR missing {art.missing_required()}")
                    had_failure = True
                continue
            fp = artifact_fingerprint(art)
            if not a.force and not a.dry_run and not ledger.needs_upload(lec.id, target, fp):
                print(f"[{target}] {lec.id}: unchanged (skipped)")
                continue
            embed_url = ""
            if target == "thinkific":
                vimeo_entry = ledger.get_lecture_entry(lec.id, "vimeo") or {}
                if vimeo_entry.get("remote_id"):
                    embed_url = f"https://player.vimeo.com/video/{vimeo_entry['remote_id']}"
            try:
                res = pub.publish_lecture(course, art, remote, dry_run=a.dry_run, embed_url=embed_url)
                print(f"[{target}] {lec.id}: {res.status} -> {res.remote_url or res.remote_id}")
                if not a.dry_run:
                    ledger.record_lecture(lec.id, target, fp, res.status, res.remote_id, res.remote_url)
                    ledger.save()
            except Exception as exc:
                had_failure = True
                print(f"[{target}] {lec.id}: FAILED ({exc})")
                if not a.dry_run:
                    ledger.record_lecture(lec.id, target, fp, "failed", error=str(exc))
                    ledger.save()
    sys.exit(1 if had_failure else 0)


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    cp = subparsers.add_parser("course", help="manage & publish structured technical video courses")
    csub = cp.add_subparsers(dest="course_cmd", required=True)

    p_list = csub.add_parser("list", help="list sections, lectures and readiness status")
    p_list.add_argument("--manifest", required=True, help="path to course YAML manifest")
    p_list.add_argument("--library-dir", help="override lecture artifacts directory")
    p_list.set_defaults(fn=_cmd_list)

    p_plat = csub.add_parser("platforms", help="list available publishing adapters and status")
    p_plat.set_defaults(fn=_cmd_platforms)

    p_qa = csub.add_parser("qa", help="validate course and lecture deliverables against Udemy/A-V specs")
    p_qa.add_argument("--manifest", required=True)
    p_qa.add_argument("--library-dir")
    p_qa.add_argument("--lecture", help="validate a single lecture ID")
    p_qa.add_argument("--strict-lectures", action="store_true", help="fail if any lecture artifact is missing")
    p_qa.add_argument("--skip-ffprobe", action="store_true")
    p_qa.set_defaults(fn=_cmd_qa)

    p_build = csub.add_parser("build", help="render SVG slides, preview HTML, SRT, notes, code.zip & FFmpeg recipe")
    p_build.add_argument("--storyboard", required=True, help="path to lecture storyboard.json")
    p_build.add_argument("--manifest", help="optional course YAML manifest")
    p_build.add_argument("--output-dir", help="override output directory")
    p_build.add_argument("--code-dir", help="override companion code directory")
    p_build.add_argument("--quiz", help="override quiz.json path")
    p_build.add_argument("--tts-provider", choices=["estimate", "edge_tts", "gemini_tts", "elevenlabs"], default="estimate")
    p_build.set_defaults(fn=_cmd_build)

    p_bc = csub.add_parser("build-course", help="build all lectures, index.html, optionally render MP4s and publish")
    p_bc.add_argument("--manifest", required=True, help="path to course YAML manifest")
    p_bc.add_argument("--courses-dir", default="courses", help="root folder holding lecture storyboards")
    p_bc.add_argument("--library-dir", help="override output directory")
    p_bc.add_argument("--ledger", help="override publish ledger JSON path")
    p_bc.add_argument("--section", help="comma list of section IDs to build (e.g. s00,s01)")
    p_bc.add_argument("--tts-provider", choices=["estimate", "edge_tts", "gemini_tts", "elevenlabs"], default="estimate")
    p_bc.add_argument("--render", action="store_true", help="run render.sh on each lecture (needs rsvg-convert + ffmpeg)")
    p_bc.add_argument("--publish", help="comma list of platforms to publish after building (e.g. udemy_bundle,youtube)")
    p_bc.add_argument("--dry-run", action="store_true")
    p_bc.add_argument("--force", action="store_true")
    p_bc.set_defaults(fn=_cmd_build_course)

    p_auto = csub.add_parser("automate", help="build, auto-review, optionally render/approve/publish, and refresh dashboard")
    src_grp = p_auto.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--manifest", help="single course YAML manifest")
    src_grp.add_argument("--all-courses", action="store_true", help="process every YAML under --manifests-dir")
    p_auto.add_argument("--manifests-dir", default="config/courses")
    p_auto.add_argument("--courses-dir", default="courses")
    p_auto.add_argument("--library-dir", default="data/courses")
    p_auto.add_argument("--bundles-dir", default="data/bundles")
    p_auto.add_argument("--section", help="comma list of section IDs")
    p_auto.add_argument("--lecture", help="single lecture ID")
    p_auto.add_argument("--tts-provider", choices=["estimate", "edge_tts", "gemini_tts", "elevenlabs"], default="estimate")
    p_auto.add_argument("--render", action="store_true", help="execute render.sh when rsvg-convert + ffmpeg are available")
    p_auto.add_argument("--auto-approve", action="store_true", help="auto-approve lectures passing all automated QA checks")
    p_auto.add_argument("--publish", help="comma list of publishing targets, or 'auto' to publish to all configured platforms")
    p_auto.add_argument("--max-uploads", help="optional per-platform upload caps per run, e.g. youtube=8,vimeo=10")
    p_auto.add_argument("--dry-run", action="store_true")
    p_auto.add_argument("--force", action="store_true")
    p_auto.add_argument("--require-human-signoff", action="store_true", help="block live uploads until all 4 human review gate checks are signed off")
    p_auto.set_defaults(fn=_cmd_automate)

    p_app = csub.add_parser("approve", help="mark lecture(s) approved after review and refresh dashboard")
    p_app.add_argument("--manifest", required=True)
    p_app.add_argument("--library-dir", default="data/courses")
    p_app.add_argument("--lecture")
    p_app.add_argument("--all-clean", action="store_true", help="approve all built/qa_passed lectures with zero errors")
    p_app.add_argument("--reviewer", default="owner")
    p_app.add_argument("--note", default="")
    p_app.set_defaults(fn=_cmd_approve)

    p_rej = csub.add_parser("reject", help="send a lecture back to review_needed with a note")
    p_rej.add_argument("--manifest", required=True)
    p_rej.add_argument("--library-dir", default="data/courses")
    p_rej.add_argument("--lecture", required=True)
    p_rej.add_argument("--reviewer", default="owner")
    p_rej.add_argument("--note", required=True)
    p_rej.set_defaults(fn=_cmd_reject)

    p_db = csub.add_parser("dashboard", help="generate static dashboard.html and optionally serve live status UI")
    p_db.add_argument("--manifests-dir", default="config/courses")
    p_db.add_argument("--courses-dir", default="courses")
    p_db.add_argument("--library-dir", default="data/courses")
    p_db.add_argument("--bundles-dir", default="data/bundles")
    p_db.add_argument("--out", help="override dashboard.html output path")
    p_db.add_argument("--host", default="127.0.0.1")
    p_db.add_argument("--port", type=int, default=8090)
    p_db.add_argument("--write-only", action="store_true", help="only write static HTML/JSON, do not start HTTP server")
    p_db.set_defaults(fn=_cmd_dashboard)

    p_tts = csub.add_parser("tts-preview", help="preview Java pronunciation lexicon rewrite for TTS")
    p_tts.add_argument("text")
    p_tts.set_defaults(fn=_cmd_tts_preview)

    p_java = csub.add_parser("run-java", help="compile/run a Java snippet safely and capture output")
    p_java.add_argument("file")
    p_java.add_argument("--jdk", default="25")
    p_java.add_argument("--preview", action="store_true")
    p_java.add_argument("--add-modules", default="")
    mode = p_java.add_mutually_exclusive_group()
    mode.add_argument("--docker", action="store_true")
    mode.add_argument("--local", action="store_true")
    p_java.set_defaults(fn=_cmd_run_java)

    p_pub = csub.add_parser("publish", help="export/upload course lectures to configured platforms")
    p_pub.add_argument("--manifest", required=True)
    p_pub.add_argument("--library-dir")
    p_pub.add_argument("--ledger", help="override SHA-256 publish ledger JSON path")
    p_pub.add_argument("--target", help="comma list of platforms (default: manifest targets)")
    p_pub.add_argument("--lecture", help="publish a single lecture ID")
    p_pub.add_argument("--dry-run", action="store_true")
    p_pub.add_argument("--force", action="store_true", help="re-upload even if SHA-256 fingerprint matches")
    p_pub.add_argument("--sync-structure", action="store_true", help="re-sync remote course/sections/playlists")
    p_pub.set_defaults(fn=_cmd_publish)

    p_por = csub.add_parser("portal", help="track manual & automated publishing progress per portal")
    psub = p_por.add_subparsers(dest="portal_cmd", required=True)
    p_pl = psub.add_parser("list", help="show Course x Portal progress matrix")
    p_pl.add_argument("--manifests-dir", default="config/courses")
    p_pl.add_argument("--courses-dir", default="courses")
    p_pl.add_argument("--library-dir", default="data/courses")
    p_pl.add_argument("--bundles-dir", default="data/bundles")
    p_pl.set_defaults(fn=_cmd_portal)
    p_ps = psub.add_parser("set", help="update status, checklist, live URL, or notes for a course portal")
    p_ps.add_argument("--course", required=True)
    p_ps.add_argument("--portal", required=True)
    p_ps.add_argument("--status", choices=list(PORTAL_STATUSES))
    p_ps.add_argument("--url", help="live http(s) URL on that portal")
    p_ps.add_argument("--check", help="comma-separated checklist keys to mark done")
    p_ps.add_argument("--uncheck", help="comma-separated checklist keys to mark undone")
    p_ps.add_argument("--note", help="notes text")
    p_ps.add_argument("--manifests-dir", default="config/courses")
    p_ps.add_argument("--courses-dir", default="courses")
    p_ps.add_argument("--library-dir", default="data/courses")
    p_ps.add_argument("--bundles-dir", default="data/bundles")
    p_ps.set_defaults(fn=_cmd_portal)

    p_rev = csub.add_parser("review", help="deep audio, video, caption, accuracy & learning review gate")
    rsub = p_rev.add_subparsers(dest="review_cmd", required=True)
    p_rr = rsub.add_parser("run", help="audit all rendered videos with ffprobe/ffmpeg + educational checks")
    rg_grp = p_rr.add_mutually_exclusive_group(required=True)
    rg_grp.add_argument("--manifest")
    rg_grp.add_argument("--all-courses", action="store_true")
    p_rr.add_argument("--manifests-dir", default="config/courses")
    p_rr.add_argument("--courses-dir", default="courses")
    p_rr.add_argument("--library-dir", default="data/courses")
    p_rr.add_argument("--bundles-dir", default="data/bundles")
    p_rr.add_argument("--lecture")
    p_rr.add_argument("--no-signals", action="store_true", help="skip ffprobe/ffmpeg signal scans")
    p_rr.add_argument("--strict", action="store_true", help="exit non-zero if any lecture fails the gate")
    p_rr.set_defaults(fn=_cmd_review)
    p_ra = rsub.add_parser("approve", help="record full 4-check human sign-off for a lecture")
    p_ra.add_argument("--course", required=True)
    p_ra.add_argument("--lecture", required=True)
    p_ra.add_argument("--reviewer", default="owner")
    p_ra.add_argument("--note", default="")
    p_ra.add_argument("--manifests-dir", default="config/courses")
    p_ra.add_argument("--courses-dir", default="courses")
    p_ra.add_argument("--library-dir", default="data/courses")
    p_ra.add_argument("--bundles-dir", default="data/bundles")
    p_ra.set_defaults(fn=_cmd_review)
    p_rj = rsub.add_parser("reject", help="request changes on a lecture in the review gate")
    p_rj.add_argument("--course", required=True)
    p_rj.add_argument("--lecture", required=True)
    p_rj.add_argument("--reviewer", default="owner")
    p_rj.add_argument("--note", required=True)
    p_rj.add_argument("--manifests-dir", default="config/courses")
    p_rj.add_argument("--courses-dir", default="courses")
    p_rj.add_argument("--library-dir", default="data/courses")
    p_rj.add_argument("--bundles-dir", default="data/bundles")
    p_rj.set_defaults(fn=_cmd_review)

    p_eco = csub.add_parser("economics", help="compare net payouts, real fixed fees, break-even, and India payout rails")
    p_eco.add_argument("--price-inr", type=float, default=1000.0)
    p_eco.add_argument("--discount", type=float, default=50.0)
    p_eco.add_argument("--monthly-sales", type=int, default=10)
    p_eco.add_argument("--fx", type=float, default=84.0)
    p_eco.add_argument("--country", default="IN")
    p_eco.add_argument("--audience", choices=["cold_start", "balanced", "own_audience"], default="cold_start")
    p_eco.set_defaults(fn=_cmd_economics)
