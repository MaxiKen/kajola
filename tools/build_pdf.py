#!/usr/bin/env python3
"""Build a single, print-ready PDF out of this Markdown handout.

Usage:
    python tools/build_pdf.py                 # full book -> dist/kajola-geology-mineral-resources-nigeria.pdf
    python tools/build_pdf.py --limit 6       # smoke test: cover + contents + 6 chapters
    python tools/build_pdf.py --no-cache      # rebuild the resized-image cache
    python tools/build_pdf.py -o out.pdf      # custom output path

Dependencies (PyPI):  pip install markdown xhtml2pdf pillow

What it does:
  * walks the parts 00..06 in order (README first at each level, then files
    and sub-folders alphabetically), preceded by README.md + CONTENTS.md;
  * converts every Markdown file to HTML (tables, fenced code), rewriting
    cross-file .md links into in-PDF anchors and wrapping figures with
    captions from their alt text;
  * resizes/caches every referenced image (in the system temp dir) so the
    PDF stays a sane size;
  * renders everything with xhtml2pdf/ReportLab on A4 pages with embedded
    DejaVu fonts, a navigable table of contents, part divider pages, and
    page numbers in the footer.
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_mod
import re
import sys
import tempfile
from pathlib import Path

try:
    import markdown
    from PIL import Image
    from xhtml2pdf import pisa
    from xhtml2pdf.config.resources import PERMISSIVE_POLICY, use_policy
except ImportError as exc:  # pragma: no cover
    sys.exit(
        f"missing dependency: {exc.name!r} — run: pip install markdown xhtml2pdf pillow"
    )

ROOT = Path(__file__).resolve().parents[1]
OUT_DEFAULT = ROOT / "dist" / "kajola-geology-mineral-resources-nigeria.pdf"
CACHE_DIR = Path(tempfile.gettempdir()) / "kajola-pdf-imgcache"

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
FONTS = {
    "regular": FONT_DIR / "DejaVuSans.ttf",
    "bold": FONT_DIR / "DejaVuSans-Bold.ttf",
    "mono": FONT_DIR / "DejaVuSansMono.ttf",
    "mono-bold": FONT_DIR / "DejaVuSansMono-Bold.ttf",
}

# (directory, divider title, one-line description)
PARTS = [
    ("00-fundamentals", "Part 0 — Fundamentals",
     "The basics everything else builds on: minerals, the rock cycle, geologic time, structures, ores, glossary."),
    ("01-general-geology", "Part I — General Geology of Nigeria",
     "The big picture: the Basement Complex, the Younger Granites, the sedimentary basins, volcanism, and the regolith."),
    ("02-rocks-of-nigeria", "Part II — The Rocks of Nigeria",
     "Rock by rock — igneous, metamorphic and sedimentary — with profiles, diagnostic features and host states."),
    ("03-mineral-resources", "Part III — Mineral Resources of Nigeria",
     "Mineral by mineral — metallic, industrial, gemstones and energy — with properties, occurrences and mining notes."),
    ("04-geological-provinces", "Part IV — Geological Provinces",
     "Where things are: the Jos Plateau tin province, schist belts, the Benue Trough, the basins, and a state-by-state table."),
    ("05-field-identification", "Part V — Field Identification",
     "Hand-specimen tests, field workflow, gossans and alteration, panning, worked examples, and safety."),
    ("06-references", "Part VI — References",
     "Key references, online resources and maps, and how to grow this handout."),
]

# characters DejaVu cannot draw -> safe replacements
CHAR_MAP = {
    "\u2705": "\u2713",   # white heavy check mark -> check mark
    "\U0001F4D1": "",     # bookmark tabs -> dropped
    "\uFE0F": "",         # emoji variation selector -> dropped
}

IMG_STANDALONE_RE = re.compile(r"<p>\s*(<img\b[^>]*>)\s*</p>", re.I | re.S)
IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
SRC_ATTR_RE = re.compile(r'src="([^"]*)"', re.I)
ALT_ATTR_RE = re.compile(r'alt="([^"]*)"', re.I)
MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
H1_RE = re.compile(r"^#\s+(.+)$", re.M)

MAX_IMG_WIDTH_PX = 1050        # photos are resized to at most this width
MAX_PNG_WIDTH_PX = 1500        # diagrams/maps keep more detail
JPEG_QUALITY = 72
DISPLAY_MAX_PT = 460.0         # text column width on A4 with our margins
INLINE_IMG_MAX_PT = 130.0


def sanitize(text: str) -> str:
    for src, dst in CHAR_MAP.items():
        text = text.replace(src, dst)
    return text


def collect_docs() -> list[tuple[Path, str | None]]:
    """Ordered (markdown file, part-dir or None) list for the whole book."""
    docs: list[tuple[Path, str | None]] = [
        (ROOT / "README.md", None),
        (ROOT / "CONTENTS.md", None),
    ]

    def walk(d: Path, part: str) -> None:
        if (d / "README.md").exists():
            docs.append((d / "README.md", part))
        entries = sorted(p for p in d.iterdir() if not p.name.startswith("."))
        for p in entries:
            if p.is_file() and p.suffix == ".md" and p.name != "README.md":
                docs.append((p, part))
        for p in entries:
            if p.is_dir() and any(p.rglob("*.md")):
                walk(p, part)

    for part_dir, _title, _desc in PARTS:
        d = ROOT / part_dir
        if d.is_dir():
            walk(d, part_dir)
    return docs


def cache_image(src: Path) -> tuple[Path, int, int]:
    """Resize + cache one image; return (cached path, width px, height px)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{src}|{src.stat().st_mtime_ns}".encode()).hexdigest()
    is_png = src.suffix.lower() == ".png"
    dst = CACHE_DIR / f"{key}{'-png.png' if is_png else '-jpg.jpg'}"
    if not dst.exists():
        im = Image.open(src)
        try:
            im.seek(0)  # animated GIF/WebP -> first frame
        except EOFError:
            pass
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, "white")
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        limit = MAX_PNG_WIDTH_PX if is_png else MAX_IMG_WIDTH_PX
        if im.width > limit:
            im = im.resize((limit, round(im.height * limit / im.width)), Image.LANCZOS)
        if is_png:
            im.save(dst, optimize=True)
        else:
            im.save(dst, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    with Image.open(dst) as cached:
        return dst, cached.width, cached.height


class Book:
    def __init__(self, docs: list[tuple[Path, str | None]]):
        self.docs = docs
        self.anchor_of: dict[Path, str] = {
            path: f"doc-{i:03d}" for i, (path, _) in enumerate(docs)
        }
        self.titles: dict[Path, str] = {}
        for path, _ in docs:
            m = H1_RE.search(sanitize(path.read_text(encoding="utf-8")))
            self.titles[path] = m.group(1).strip() if m else path.stem

    # ---------- per-document processing ----------

    def rewrite_links(self, text: str, base: Path) -> str:
        def repl(m: re.Match) -> str:
            label, target = m.group(1), m.group(2)
            path_part, frag = (target.split("#", 1) + [""])[:2]
            if path_part.endswith(".md"):
                resolved = (base / path_part).resolve()
                anchor = self.anchor_of.get(resolved)
                if anchor:
                    return f"[{label}](#{anchor})"
            return m.group(0)

        return MD_LINK_RE.sub(repl, text)

    def doc_html(self, path: Path) -> str:
        text = sanitize(path.read_text(encoding="utf-8"))
        text = self.rewrite_links(text, path.parent)
        body = markdown.markdown(
            text,
            extensions=["tables", "fenced_code", "sane_lists"],
            output_format="html5",
        )
        body = self.process_images(body, path.parent)
        anchor = self.anchor_of[path]
        return f'<div class="chapter"><a name="{anchor}"></a>{body}</div>'

    def process_images(self, body: str, base: Path) -> str:
        def fmt_img(m: re.Match) -> str:
            tag = m.group(0)
            src_m = SRC_ATTR_RE.search(tag)
            if not src_m:
                return tag
            src = src_m.group(1)
            if src.startswith(("http:", "https:", "data:")):
                return tag
            img_path = (base / src).resolve()
            if not img_path.exists():
                return tag
            cached, w, h = cache_image(img_path)
            disp = min(DISPLAY_MAX_PT, w * 0.75)
            alt_m = ALT_ATTR_RE.search(tag)
            alt = alt_m.group(1) if alt_m else ""
            return (
                f'<img src="{cached}" alt="{alt}" '
                f'style="width: {disp:.1f}pt" />'
            )

        body = IMG_TAG_RE.sub(fmt_img, body)

        def wrap_standalone(m: re.Match) -> str:
            img = m.group(1)
            alt_m = ALT_ATTR_RE.search(img)
            alt = html_mod.unescape(alt_m.group(1)) if alt_m else ""
            caption = f'<div class="cap">{alt}</div>' if alt else ""
            return f'<div class="fig">{img}{caption}</div>'

        return IMG_STANDALONE_RE.sub(wrap_standalone, body)

    # ---------- book assembly ----------

    def cover(self) -> str:
        return """
<div class="cover">
  <div class="cover-kicker">FIELD HANDOUT &middot; EXPLORATION GEOLOGY</div>
  <h1 class="cover-title">Geology &amp; Mineral<br/>Resources of Nigeria</h1>
  <div class="cover-sub">A basics-to-expert guide for the exploration geologist &mdash;
  identifying the rocks and minerals you actually meet in the field: profiles,
  host states, provinces, field tests and references.</div>
  <div class="cover-rule"></div>
  <div class="cover-meta">
    Compiled from the Kajola Markdown handout<br/>
    December 2026
  </div>
</div>"""

    def toc(self) -> str:
        parts_by_dir = {d: (t, desc) for d, t, desc in PARTS}
        out = ['<div class="chapter toc"><h1 class="chapter-h">Contents</h1>']
        current_part = None
        for path, part in self.docs:
            if part != current_part:
                current_part = part
                if part is None:
                    out.append('<div class="toc-part">Front matter</div>')
                else:
                    title = parts_by_dir.get(part, (part, ""))[0]
                    out.append(f'<div class="toc-part">{html_mod.escape(title)}</div>')
            rel = path.relative_to(ROOT)
            out.append(
                f'<div class="toc-item"><a href="#{self.anchor_of[path]}">'
                f"{html_mod.escape(self.titles[path])}</a>"
                f'<div class="toc-file">{html_mod.escape(str(rel))}</div></div>'
            )
        out.append("</div>")
        return "\n".join(out)

    def part_pages(self) -> dict[str, str]:
        pages = {}
        for part_dir, title, desc in PARTS:
            items = [
                f'<li><a href="#{self.anchor_of[p]}">{html_mod.escape(self.titles[p])}</a></li>'
                for p, part in self.docs
                if part == part_dir
            ]
            pages[part_dir] = (
                f'<div class="partpage">'
                f'<div class="part-kicker">{html_mod.escape(title.split(" — ")[0])}</div>'
                f'<h1 class="part-h">{html_mod.escape(title.split(" — ", 1)[1] if " — " in title else title)}</h1>'
                f'<div class="part-desc">{html_mod.escape(desc)}</div>'
                f'<ul class="part-list">{"".join(items)}</ul>'
                f"</div>"
            )
        return pages

    def head(self) -> str:
        faces = []
        css_faces = [
            ("DejaVuBody", FONTS["regular"], "normal", "normal"),
            ("DejaVuBody", FONTS["bold"], "bold", "normal"),
            ("DejaVuBody", FONTS["regular"], "normal", "italic"),
            ("DejaVuBody", FONTS["bold"], "bold", "italic"),
            ("DejaVuMono", FONTS["mono"], "normal", "normal"),
            ("DejaVuMono", FONTS["mono-bold"], "bold", "normal"),
        ]
        for family, path, weight, style in css_faces:
            faces.append(
                f"@font-face {{ font-family: {family}; src: url('{path}'); "
                f"font-weight: {weight}; font-style: {style}; }}"
            )
        css = "\n".join(faces) + r"""
@page {
  size: a4;
  margin: 20mm 17mm 22mm 17mm;
  @bottom-left {
    content: "Geology & Mineral Resources of Nigeria";
    font-family: DejaVuBody; font-size: 7.5pt; color: #6b6354;
  }
  @bottom-right {
    content: counter(page) " / " counter(pages);
    font-family: DejaVuBody; font-size: 7.5pt; color: #6b6354;
  }
}
body { font-family: DejaVuBody; font-size: 9.8pt; line-height: 1.45; color: #20201e; }
h1, h2, h3, h4, h5 { font-family: DejaVuBody; color: #7a4a1e; }
.chapter { page-break-before: always; }
.chapter-h { font-size: 19pt; margin-bottom: 10pt; }
h1 { font-size: 19pt; margin-bottom: 10pt; }
h2 { font-size: 12.5pt; margin-top: 14pt; margin-bottom: 5pt; }
h3 { font-size: 10.8pt; margin-top: 11pt; margin-bottom: 4pt; }
h4 { font-size: 10pt; margin-top: 9pt; margin-bottom: 3pt; }
p { margin-top: 0pt; margin-bottom: 7pt; }
li { margin-bottom: 3pt; }
ul, ol { margin-top: 2pt; margin-bottom: 8pt; }
blockquote { margin: 8pt 0pt 8pt 0pt; padding: 6pt 10pt; background-color: #f4efe4;
             border-left: 3pt solid #b9883e; font-size: 9.2pt; }
table { width: 100%; font-size: 7.6pt; margin: 8pt 0pt 10pt 0pt; }
th { background-color: #ece2cd; color: #3c2c12; padding: 3.5pt; border: 1px solid #b9ab90; }
td { padding: 3.5pt; border: 1px solid #b9ab90; vertical-align: top; }
code, pre { font-family: DejaVuMono; font-size: 8.2pt; }
pre { background-color: #f2f0ea; padding: 6pt 8pt; margin: 6pt 0pt 8pt 0pt; }
a { color: #6b4514; }
.fig { margin: 10pt 0pt 12pt 0pt; text-align: center; page-break-inside: avoid; }
.cap { font-size: 8pt; color: #5f584c; margin-top: 3pt; text-align: center; }
hr { border-top: 1px solid #c9bda4; margin: 12pt 0pt; }

/* cover */
.cover { page-break-after: always; padding-top: 60mm; }
.cover-kicker { font-size: 10pt; letter-spacing: 1pt; color: #8a6a3c; margin-bottom: 14pt; }
.cover-title { font-size: 34pt; line-height: 1.15; color: #5c3a16; margin-bottom: 16pt; }
.cover-sub { font-size: 12pt; line-height: 1.55; color: #3c352a; margin-bottom: 22pt; }
.cover-rule { border-top: 3pt solid #b9883e; width: 120pt; margin-bottom: 22pt; }
.cover-meta { font-size: 10pt; color: #6a6254; line-height: 1.6; }

/* part divider pages */
.partpage { page-break-before: always; padding-top: 120mm; }
.part-kicker { font-size: 12pt; letter-spacing: 1pt; color: #8a6a3c; margin-bottom: 8pt; }
.part-h { font-size: 26pt; color: #5c3a16; margin-bottom: 12pt; }
.part-desc { font-size: 11pt; color: #3c352a; line-height: 1.55; margin-bottom: 18pt; }
.part-list { font-size: 9.5pt; color: #3c352a; }

/* table of contents */
.toc-part { font-size: 11pt; color: #7a4a1e; margin-top: 12pt; margin-bottom: 4pt; }
.toc-item { font-size: 9.5pt; margin-bottom: 5pt; }
.toc-file { color: #8d8474; font-size: 7.5pt; margin-top: 1pt; }
"""
        return (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<title>Geology &amp; Mineral Resources of Nigeria</title>"
            f"<style>{css}</style></head><body>"
        )

    def build_html(self, limit: int | None) -> str:
        part_pages = self.part_pages()
        out = [self.head(), self.cover(), self.toc()]
        count = 0
        last_part = object()
        for path, part in self.docs:
            if limit is not None and count >= limit:
                break
            if part != last_part:
                if part in part_pages:
                    out.append(part_pages[part])
                last_part = part
            out.append(self.doc_html(path))
            count += 1
        out.append("</body></html>")
        return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-o", "--output", type=Path, default=OUT_DEFAULT)
    ap.add_argument("--limit", type=int, default=None,
                    help="render only the first N content documents (smoke test)")
    ap.add_argument("--no-cache", action="store_true",
                    help="ignore and rebuild the resized-image cache")
    args = ap.parse_args()

    for name, path in FONTS.items():
        if not path.exists():
            sys.exit(f"required font missing: {name} -> {path}")

    if args.no_cache and CACHE_DIR.exists():
        for f in CACHE_DIR.iterdir():
            f.unlink()

    docs = collect_docs()
    print(f"{len(docs)} markdown documents", flush=True)
    book = Book(docs)
    print("assembling HTML ...", flush=True)
    html = book.build_html(args.limit)
    print(f"HTML assembled: {len(html) / 1e6:.1f} MB", flush=True)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    print(f"rendering PDF -> {args.output}", flush=True)
    with use_policy(PERMISSIVE_POLICY):
        with open(args.output, "wb") as fh:
            status = pisa.CreatePDF(
                html,
                dest=fh,
                encoding="utf-8",
            )
    if status.err:
        print(f"PISA reported {status.err} error(s)", file=sys.stderr)
        return 1
    size = args.output.stat().st_size
    print(f"done: {args.output} ({size / 1e6:.1f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
