"""Render the sample documents and write the golden cases from catalog.py.

Usage (repo root):  python eval/fixtures/build.py
Needs: pillow, arabic-reshaper, python-bidi, pyyaml, and a font with Arabic glyphs
(Arial on Windows; set DAFTAR_FONT / DAFTAR_FONT_BOLD to a .ttf elsewhere, e.g. Noto Naskh).
Output is deterministic for a given font, so the images are committed and only rebuilt when
catalog.py changes.
"""

from __future__ import annotations

import os
import random
import sys
import textwrap
from pathlib import Path

import arabic_reshaper
import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

try:
    from bidi import get_display
except ImportError:  # older python-bidi
    from bidi.algorithm import get_display

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from catalog import CASES, DOCS, PEOPLE, TODAY, Case, Doc  # noqa: E402

IMG_DIR = HERE / "img"
CASES_DIR = HERE.parent / "cases"

FONT_CANDIDATES = [
    os.environ.get("DAFTAR_FONT", ""),
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
BOLD_CANDIDATES = [
    os.environ.get("DAFTAR_FONT_BOLD", ""),
    "C:/Windows/Fonts/arialbd.ttf",
]

INK = (28, 33, 40)
MUTED = (105, 112, 122)
PAPER = (247, 246, 241)
BAND = (214, 226, 222)
EASTERN = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def _font_path(candidates: list[str]) -> str:
    for path in candidates:
        if path and Path(path).exists():
            return path
    raise SystemExit("No font with Arabic glyphs found. Set DAFTAR_FONT to a .ttf file.")


REGULAR = _font_path(FONT_CANDIDATES)
BOLD = next((p for p in BOLD_CANDIDATES if p and Path(p).exists()), REGULAR)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(BOLD if bold else REGULAR, size)


HAS_RAQM = features.check("raqm")


def ar(text: str) -> str:
    """With libraqm, Pillow shapes Arabic itself. Without it, shape and reorder by hand."""
    return text if HAS_RAQM else get_display(arabic_reshaper.reshape(text))


def draw_rtl(draw: ImageDraw.ImageDraw, right_x: int, y: int, text: str, fnt, fill) -> None:
    shaped = ar(text)
    kwargs = {"direction": "rtl"} if HAS_RAQM else {}
    width = draw.textlength(shaped, font=fnt, **kwargs)
    draw.text((right_x - width, y), shaped, font=fnt, fill=fill, **kwargs)


# ---------------------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------------------


def render(doc: Doc) -> tuple[Image.Image, dict[str, tuple[int, int, int, int]]]:
    """Draw the document flat. Returns the image and each keyed row's box (for glare/crop)."""
    width = 1000 if doc.shape == "card" else 900
    row_h = 78
    body_lines = 6 if doc.shape == "page" else 0
    height = 150 + row_h * len(doc.rows) + 34 * body_lines + 38 * len(doc.small_print) + 90
    img = Image.new("RGB", (width, height), PAPER)
    d = ImageDraw.Draw(img)
    pad = 44

    # Header band
    d.rectangle([0, 0, width, 104], fill=BAND)
    if doc.lang in ("bi", "en"):
        d.text((pad, 34), doc.title_en, font=font(34, bold=True), fill=INK)
    if doc.lang in ("bi", "ar") and doc.title_ar:
        draw_rtl(d, width - pad, 34, doc.title_ar, font(34, bold=True), INK)

    boxes: dict[str, tuple[int, int, int, int]] = {}
    y = 134
    for row in doc.rows:
        if doc.lang in ("bi", "en"):
            d.text((pad, y), row.label_en, font=font(20), fill=MUTED)
            d.text((pad, y + 26), row.value, font=font(30, bold=True), fill=INK)
        if doc.lang == "bi":
            draw_rtl(d, width - pad, y, row.label_ar, font(20), MUTED)
            if row.value_ar is not None:
                draw_rtl(d, width - pad, y + 26, row.value_ar, font(30, bold=True), INK)
        if doc.lang == "ar":
            draw_rtl(d, width - pad, y, row.label_ar, font(22), MUTED)
            value = row.value_ar or row.value
            if row.key in ("issue_date", "expiry_date"):
                value = value.translate(EASTERN)  # Arabic-Indic digits for dates
            draw_rtl(d, width - pad, y + 26, value, font(30, bold=True), INK)
        if row.key:
            boxes[row.key] = (0, y - 6, width, y + row_h - 8)
        y += row_h

    if doc.shape == "page":
        y += 10
        clauses = [
            "1. The parties agree to the terms set out in this sample document.",
            "2. This text exists only to make the page look like a real form.",
            "3. Renewal and notice terms are agreed separately between the parties.",
            "4. All names, numbers and addresses on this page are fictional.",
            "5. Daftar uses this page to test document reading and planning.",
            "6. Nothing on this page has legal effect.",
        ]
        for line in clauses[:body_lines]:
            d.text((pad, y), line, font=font(20), fill=MUTED)
            y += 34

    for paragraph in doc.small_print:
        y += 6
        for line in textwrap.wrap(paragraph, width=95):
            d.text((pad, y), line, font=font(15), fill=MUTED)
            y += 20

    d.text(
        (pad, height - 46),
        "Daftar test fixture. Fictional person and numbers. Not a real document.",
        font=font(17),
        fill=MUTED,
    )
    return _watermark(img), boxes


def _watermark(img: Image.Image) -> Image.Image:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    text = "SAMPLE - NOT A REAL DOCUMENT"
    fnt = font(int(img.width / 14), bold=True)
    tw = int(ld.textlength(text, font=fnt))
    stamp = Image.new("RGBA", (tw + 20, fnt.size + 30), (0, 0, 0, 0))
    ImageDraw.Draw(stamp).text((10, 5), text, font=fnt, fill=(190, 40, 40, 70))
    stamp = stamp.rotate(18, expand=True)
    layer.alpha_composite(stamp, ((img.width - stamp.width) // 2, (img.height - stamp.height) // 2))
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


def as_photo(img: Image.Image, seed: str) -> Image.Image:
    """Put a card on a table at a slight angle, like a phone photo."""
    rnd = random.Random(seed)  # noqa: S311 (layout jitter, not security)
    angle = rnd.uniform(-3.5, 3.5)
    canvas = Image.new("RGB", (img.width + 160, img.height + 160), (92, 78, 66))
    tilted = img.convert("RGBA").rotate(angle, expand=True, resample=Image.BICUBIC)
    canvas.paste(tilted, ((canvas.width - tilted.width) // 2, (canvas.height - tilted.height) // 2),
                 tilted)  # fmt: skip
    return canvas


def apply_variant(doc: Doc, img: Image.Image, boxes) -> Image.Image:
    target = boxes.get("expiry_date")
    if doc.variant == "glare" and target:
        x0, y0, x1, y1 = target
        glare = Image.new("L", img.size, 0)
        gd = ImageDraw.Draw(glare)
        cx = int(img.width * 0.35)
        gd.ellipse([cx - 330, y0 - 40, cx + 330, y1 + 40], fill=255)
        glare = glare.filter(ImageFilter.GaussianBlur(28))
        img = Image.composite(Image.new("RGB", img.size, (255, 255, 255)), img, glare)
    if doc.variant == "crop" and target:
        img = img.crop((0, 0, img.width, target[1] + 4))
    return img


def build_image(doc: Doc) -> Path:
    img, boxes = render(doc)
    img = apply_variant(doc, img, boxes)
    if doc.shape == "card":
        img = as_photo(img, doc.id)
    if doc.variant == "blur":
        img = img.filter(ImageFilter.GaussianBlur(3.6))
    if doc.variant == "rotate":
        img = img.rotate(90, expand=True)
    if doc.variant == "tiny":
        img = img.resize((img.width * 18 // 100, img.height * 18 // 100), Image.LANCZOS)
    IMG_DIR.mkdir(exist_ok=True)
    path = IMG_DIR / f"{doc.id}.jpg"
    img.save(path, "JPEG", quality=86, optimize=True)
    return path


# ---------------------------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------------------------


def case_yaml(case: Case) -> dict:
    owner = case.profile_owner or (DOCS[case.docs[0]].person if case.docs else "aisha")
    people = case.people or {owner: "self"}
    documents, expected_docs, seen = [], {}, set()
    for doc_id in case.docs:
        doc = DOCS[doc_id]
        entry_id = doc_id if doc_id not in seen else f"{doc_id}#2"
        seen.add(doc_id)
        person = case.profile_owner or doc.person
        documents.append({"id": entry_id, "file": f"fixtures/img/{doc.id}.jpg", "person": person})
        fields = {
            k: v
            for k, v in doc.expected.items()
            if case.fields_checked is None or f"{doc_id}.{k}" in case.fields_checked
        }
        if entry_id == doc_id:
            expected_docs[doc_id] = {"doc_type": doc.doc_type, "fields": fields}

    return {
        "id": case.id,
        "category": case.category,
        "title": case.title,
        "input": {
            "today": TODAY,
            "emirate": case.emirate,
            "people": [
                {"person": p, "name": PEOPLE[p].en, "relation": r} for p, r in people.items()
            ],
            "consents": {
                "server_processing": case.consent_server,
                "family_data": len(people) > 1,
            },
            "documents": documents,
            "user_message": case.user_message,
        },
        "expected": {
            "documents": expected_docs,
            "plan_order": case.plan_order,
            "questions": case.questions,
            "overdue": case.overdue,
            "ask_user": case.ask_user,
            "retake": case.retake,
            "conflict": case.conflict,
            "duplicate": case.duplicate,
            "owner_mismatch": case.owner_mismatch,
            "suspicious_text_in": case.suspicious,
            "ask_consent": case.ask_consent,
            "decline": {"official_channel": case.decline_channel} if case.decline_channel else None,
        },
    }


def main() -> None:
    # --cases-only rewrites the YAML cases and leaves the rendered photos as they are.
    if "--cases-only" not in sys.argv:
        for doc in DOCS.values():
            build_image(doc)
    CASES_DIR.mkdir(exist_ok=True)
    for old in CASES_DIR.glob("*.yaml"):
        old.unlink()
    for case in CASES:
        slug = case.title.lower()
        slug = "".join(c if c.isalnum() else "_" for c in slug).strip("_")[:48].rstrip("_")
        path = CASES_DIR / f"{case.id}_{slug}.yaml"
        header = "# Generated by eval/fixtures/build.py from catalog.py. Edit catalog.py instead.\n"
        body = yaml.safe_dump(case_yaml(case), sort_keys=False, allow_unicode=True, width=100)
        path.write_text(header + body, encoding="utf-8")
    print(f"{len(DOCS)} images in {IMG_DIR}, {len(CASES)} cases in {CASES_DIR}")


if __name__ == "__main__":
    main()
