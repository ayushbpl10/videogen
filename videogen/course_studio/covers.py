"""Generate clean, 100% text-free 1500x844 Udemy/platform course cover artwork (SVG + optional PNG)."""
from __future__ import annotations

from pathlib import Path

from .render_local import find_rasterizer, rasterize_svg


def _cover_svg(theme: str) -> str:
    """Return studio-grade geometric developer cover art with ZERO text/letters/numbers."""
    if theme == "upgrade":
        # Ascending parallel concurrency rings & modular upgrade turbine (dark navy + gold + cyan + emerald)
        return """<svg xmlns="http://www.w3.org/2000/svg" width="1500" height="844" viewBox="0 0 1500 844">
  <defs>
    <radialGradient id="bg" cx="50%" cy="48%" r="72%">
      <stop offset="0%" stop-color="#17243d"/>
      <stop offset="55%" stop-color="#0e1627"/>
      <stop offset="100%" stop-color="#080c15"/>
    </radialGradient>
    <radialGradient id="glowGold" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#f5b82e" stop-opacity="0.42"/>
      <stop offset="100%" stop-color="#f5b82e" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glowCyan" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#62d0d8" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#62d0d8" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="accent1" x1="0%" y1="100%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#62d0d8"/>
      <stop offset="55%" stop-color="#f5b82e"/>
      <stop offset="100%" stop-color="#8fbc6a"/>
    </linearGradient>
    <linearGradient id="accent2" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#f5b82e" stop-opacity="0.95"/>
      <stop offset="100%" stop-color="#62d0d8" stop-opacity="0.25"/>
    </linearGradient>
  </defs>
  <rect width="1500" height="844" fill="url(#bg)"/>
  <g opacity="0.11" stroke="#62d0d8" stroke-width="1">
    <path d="M0 140 H1500 M0 280 H1500 M0 420 H1500 M0 560 H1500 M0 700 H1500"/>
    <path d="M150 0 V844 M300 0 V844 M450 0 V844 M600 0 V844 M750 0 V844 M900 0 V844 M1050 0 V844 M1200 0 V844 M1350 0 V844"/>
  </g>
  <circle cx="930" cy="420" r="370" fill="url(#glowCyan)"/>
  <circle cx="520" cy="460" r="320" fill="url(#glowGold)"/>
  <g transform="translate(830,422)" fill="none">
    <circle r="310" stroke="#283959" stroke-width="2"/>
    <circle r="265" stroke="url(#accent1)" stroke-width="7" stroke-dasharray="280 80 120 60"/>
    <circle r="215" stroke="#62d0d8" stroke-width="3" stroke-opacity="0.7" stroke-dasharray="18 14"/>
    <circle r="165" stroke="url(#accent2)" stroke-width="10" stroke-dasharray="340 110"/>
    <circle r="110" stroke="#8fbc6a" stroke-width="5" stroke-opacity="0.85" stroke-dasharray="90 35"/>
    <circle r="58" fill="#121d33" stroke="#f5b82e" stroke-width="4"/>
    <circle r="22" fill="#f5b82e"/>
  </g>
  <g fill="none" stroke="url(#accent1)" stroke-width="5" stroke-linecap="round">
    <path d="M120 640 C 310 640, 350 510, 520 510 S 660 422, 830 422" opacity="0.9"/>
    <path d="M120 570 C 290 570, 360 430, 520 430 S 680 370, 830 422" opacity="0.65"/>
    <path d="M120 500 C 300 500, 380 350, 540 350 S 700 320, 830 422" opacity="0.45"/>
    <path d="M120 710 C 330 710, 390 585, 560 585 S 710 475, 830 422" opacity="0.5"/>
  </g>
  <g fill="#152238" stroke="#62d0d8" stroke-width="2.5">
    <polygon points="240,210 305,248 305,322 240,360 175,322 175,248"/>
    <polygon points="365,140 415,169 415,227 365,256 315,227 315,169" stroke="#f5b82e"/>
    <polygon points="1240,170 1300,205 1300,275 1240,310 1180,275 1180,205" stroke="#8fbc6a"/>
    <polygon points="1290,560 1355,598 1355,672 1290,710 1225,672 1225,598" stroke="#f5b82e"/>
  </g>
  <g fill="#f5b82e">
    <circle cx="520" cy="510" r="8"/><circle cx="520" cy="430" r="6" fill="#62d0d8"/>
    <circle cx="540" cy="350" r="6" fill="#8fbc6a"/><circle cx="560" cy="585" r="6"/>
  </g>
</svg>
"""
    # Beginner-to-production layered isometric architecture blocks (dark navy + gold + cyan)
    return """<svg xmlns="http://www.w3.org/2000/svg" width="1500" height="844" viewBox="0 0 1500 844">
  <defs>
    <radialGradient id="bg" cx="52%" cy="46%" r="74%">
      <stop offset="0%" stop-color="#1a2744"/>
      <stop offset="56%" stop-color="#0f1729"/>
      <stop offset="100%" stop-color="#080c15"/>
    </radialGradient>
    <radialGradient id="glowAmber" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#f5b82e" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="#f5b82e" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glowTeal" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#62d0d8" stop-opacity="0.36"/>
      <stop offset="100%" stop-color="#62d0d8" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="topGold" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ffd264"/>
      <stop offset="100%" stop-color="#d89214"/>
    </linearGradient>
    <linearGradient id="topCyan" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#86eaf0"/>
      <stop offset="100%" stop-color="#2fa2ad"/>
    </linearGradient>
    <linearGradient id="topGreen" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#b4e08a"/>
      <stop offset="100%" stop-color="#5d9640"/>
    </linearGradient>
  </defs>
  <rect width="1500" height="844" fill="url(#bg)"/>
  <g opacity="0.1" stroke="#f5b82e" stroke-width="1">
    <path d="M0 140 H1500 M0 280 H1500 M0 420 H1500 M0 560 H1500 M0 700 H1500"/>
    <path d="M150 0 V844 M300 0 V844 M450 0 V844 M600 0 V844 M750 0 V844 M900 0 V844 M1050 0 V844 M1200 0 V844 M1350 0 V844"/>
  </g>
  <circle cx="750" cy="430" r="410" fill="url(#glowTeal)"/>
  <circle cx="750" cy="340" r="290" fill="url(#glowAmber)"/>
  <!-- Isometric ascending platform stack -->
  <g transform="translate(750,620)">
    <polygon points="0,-130 290,10 0,150 -290,10" fill="#182742" stroke="#62d0d8" stroke-width="2.5"/>
    <polygon points="-290,10 0,150 0,185 -290,45" fill="#101a2e"/>
    <polygon points="290,10 0,150 0,185 290,45" fill="#132038"/>
  </g>
  <g transform="translate(750,490)">
    <polygon points="0,-115 230,0 0,115 -230,0" fill="#1b2d4d" stroke="#f5b82e" stroke-width="2.5"/>
    <polygon points="-230,0 0,115 0,148 -230,33" fill="#121e35"/>
    <polygon points="230,0 0,115 0,148 230,33" fill="#15243f"/>
  </g>
  <g transform="translate(750,365)">
    <polygon points="0,-96 170,0 0,96 -170,0" fill="url(#topCyan)" opacity="0.92"/>
    <polygon points="-170,0 0,96 0,126 -170,30" fill="#1d6f78"/>
    <polygon points="170,0 0,96 0,126 170,30" fill="#238893"/>
  </g>
  <g transform="translate(750,235)">
    <polygon points="0,-72 118,0 0,72 -118,0" fill="url(#topGold)"/>
    <polygon points="-118,0 0,72 0,102 -118,30" fill="#a86d0b"/>
    <polygon points="118,0 0,72 0,102 118,30" fill="#c78412"/>
  </g>
  <!-- Orbiting feature nodes -->
  <g fill="none" stroke="#62d0d8" stroke-opacity="0.4" stroke-width="2">
    <ellipse cx="750" cy="400" rx="490" ry="185"/>
    <ellipse cx="750" cy="400" rx="420" ry="140" stroke="#f5b82e" stroke-opacity="0.32" transform="rotate(-12 750 400)"/>
  </g>
  <g>
    <circle cx="290" cy="340" r="34" fill="#16233c" stroke="#f5b82e" stroke-width="3"/>
    <circle cx="290" cy="340" r="10" fill="#f5b82e"/>
    <circle cx="1210" cy="445" r="38" fill="#16233c" stroke="#62d0d8" stroke-width="3"/>
    <circle cx="1210" cy="445" r="12" fill="#62d0d8"/>
    <circle cx="1095" cy="230" r="26" fill="#16233c" stroke="url(#topGreen)" stroke-width="3"/>
    <circle cx="1095" cy="230" r="9" fill="#8fbc6a"/>
    <circle cx="385" cy="560" r="24" fill="#16233c" stroke="#62d0d8" stroke-width="2.5"/>
    <circle cx="385" cy="560" r="8" fill="#62d0d8"/>
  </g>
</svg>
"""


def generate_course_cover(course_id: str, out_dir: Path, *, render_png: bool = True) -> tuple[Path, Path | None]:
    """Write text-free 1500x844 course_cover.svg (and PNG if a rasterizer is available)."""
    theme = "upgrade" if "upgrade" in course_id else "scratch"
    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path = out_dir / "course_cover.svg"
    svg_path.write_text(_cover_svg(theme), encoding="utf-8")
    png_path: Path | None = None
    if render_png and find_rasterizer():
        candidate = out_dir / "course_cover.png"
        rasterize_svg(svg_path, candidate, 1500, 844)
        png_path = candidate
    return svg_path, png_path
