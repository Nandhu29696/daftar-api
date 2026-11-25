"""Reader agent (D-032): one document photo or PDF in, checked `ReaderOutput` out.

The vision model reads the page (prompts/reader.md). Everything it returns is then checked in
plain code, because a model's confidence is not proof:

- dates must be real Gregorian dates in a believable range; day-first `15/01/2027` and
  Arabic-Indic digits are converted, anything else (a Hijri date, a smudge) becomes "not read";
- an expiry before the issue date, or decades away (as in "valid until 2099"), is marked unsure;
- every field the type needs is present, extra keys are dropped, unknown types become `other`.

Dates below the confidence threshold are never saved as confirmed: the user checks them
(Agent Card 3, D-034). The photo is converted to a plain JPEG first, which also drops its
EXIF data (location, device), and is not kept on the server.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from PIL import Image, ImageOps

from app.agents.schemas import DATE_FIELDS, REQUIRED_FIELDS, DocType, FieldReading, ReaderOutput
from app.gateway import GatewayResult, ModelGateway, image_part

PROMPT = (Path(__file__).parent / "prompts" / "reader.md").read_text(encoding="utf-8")
MAX_SIDE_PX = 2000  # enough for small print; keeps the request well under provider limits
PDF_DPI = 200
UNSURE = 0.5  # confidence given to a value the code doubts; below the 0.80 threshold
LONGEST_VALIDITY_YEARS = 15  # no UAE life-admin document runs longer (passports: 10)
# Documents with a fixed term. UAE health insurance is issued for one year (a little more
# allows for a late start date).
MAX_VALIDITY_DAYS = {DocType.HEALTH_INSURANCE: 400}
AMOUNT_FIELDS = {"annual_rent_aed"}  # stored as digits: "AED 85,000.00" -> "85000"

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$")


class UnreadableFile(ValueError):
    """The upload is not an image or PDF that can be opened."""


@dataclass
class ReadResult:
    output: ReaderOutput
    run: GatewayResult


def prepare_image(data: bytes, mime: str) -> bytes:
    """Any accepted upload as an upright RGB JPEG, at most MAX_SIDE_PX, without EXIF."""
    try:
        if mime == "application/pdf":
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(data)
            if len(pdf) == 0:
                raise UnreadableFile("The PDF has no pages.")
            image = pdf[0].render(scale=PDF_DPI / 72).to_pil()
        else:
            image = Image.open(io.BytesIO(data))
            image = ImageOps.exif_transpose(image)  # phone photos often store rotation in EXIF
    except UnreadableFile:
        raise
    except Exception as err:  # Pillow and PDFium raise many types for broken files
        raise UnreadableFile("That file couldn't be opened as a photo or PDF.") from err

    image = image.convert("RGB")
    image.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)  # a fresh JPEG carries no EXIF
    return out.getvalue()


def to_iso_date(value: str | None) -> date | None:
    """A printed date as a real date, or None. Day comes before month on UAE documents."""
    if not value:
        return None
    text = value.strip().translate(_DIGITS)
    if m := _ISO.match(text):
        y, mo, d = (int(g) for g in m.groups())
    elif m := _DAY_FIRST.match(text):
        d, mo, y = (int(g) for g in m.groups())
    else:
        return None
    # Hijri years (14xx) fall below this range, so they are asked about, not stored. Far-future
    # years stay, so the user sees what was printed; check() marks them unsure.
    if not 1950 <= y <= 2200:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _doubt(reading: FieldReading, reason: str) -> FieldReading:
    return FieldReading(
        value=reading.value,
        confidence=min(reading.confidence, UNSURE),
        unreadable_reason=reason,
    )


def check(output: ReaderOutput, today: date) -> ReaderOutput:
    """Apply the code-side rules to what the model returned. Never raises confidence."""
    doc_type = output.doc_type if output.doc_type in REQUIRED_FIELDS else DocType.OTHER
    fields: dict[str, FieldReading] = {}

    for name in REQUIRED_FIELDS[doc_type]:
        reading = output.fields.get(name)
        if reading is None or reading.value is None or not str(reading.value).strip():
            reason = reading.unreadable_reason if reading else None
            fields[name] = FieldReading(
                value=None, confidence=0.0, unreadable_reason=reason or "not found on the document"
            )
            continue
        if name in DATE_FIELDS:
            parsed = to_iso_date(reading.value)
            if parsed is None:
                fields[name] = FieldReading(
                    value=None,
                    confidence=0.0,
                    unreadable_reason=f"printed as {reading.value!r}, not a usable date",
                )
                continue
            reading = FieldReading(
                value=parsed.isoformat(),
                confidence=reading.confidence,
                unreadable_reason=reading.unreadable_reason,
            )
        elif name in AMOUNT_FIELDS:
            digits = re.sub(r"[^\d.]", "", str(reading.value).translate(_DIGITS))
            reading = reading.model_copy(update={"value": digits.removesuffix(".00") or None})
        fields[name] = reading

    issue, expiry = fields.get("issue_date"), fields.get("expiry_date")
    if expiry and expiry.value:
        expiry_date = date.fromisoformat(expiry.value)
        if expiry_date.year > today.year + LONGEST_VALIDITY_YEARS:
            fields["expiry_date"] = _doubt(expiry, "expiry is later than any such document runs")
        max_days = MAX_VALIDITY_DAYS.get(doc_type)
        if (
            max_days
            and issue
            and issue.value
            and (expiry_date - date.fromisoformat(issue.value)).days > max_days
        ):
            # A misread digit (٢٠٢٦ read as 2024) shows up as an impossible validity period.
            fields["issue_date"] = _doubt(issue, "longer than such a document is ever valid")
            fields["expiry_date"] = _doubt(
                fields["expiry_date"], "longer than such a document is ever valid"
            )
        if issue and issue.value and date.fromisoformat(issue.value) >= expiry_date:
            fields["issue_date"] = _doubt(issue, "issue date is not before the expiry date")
            fields["expiry_date"] = _doubt(
                fields["expiry_date"], "expiry date is not after the issue date"
            )

    return ReaderOutput(
        doc_type=doc_type,
        doc_type_confidence=output.doc_type_confidence,
        language=output.language,
        fields=fields,
        suspicious_text=(output.suspicious_text or "").strip() or None,
        retake_needed=output.retake_needed,
    )


def read_document(gateway: ModelGateway, data: bytes, mime: str, today: date) -> ReadResult:
    """Read one upload. Raises UnreadableFile, or GatewayError when no model answers."""
    jpeg = prepare_image(data, mime)
    messages = [
        {"role": "system", "content": PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Read this document. Reply with the JSON object only."},
                image_part(jpeg, "image/jpeg"),
            ],
        },
    ]
    output, run = gateway.chat_json("reader", messages, ReaderOutput)
    return ReadResult(output=check(output, today), run=run)
