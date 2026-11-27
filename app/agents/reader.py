"""Reader agent (D-032): one document photo or PDF in, checked `ReaderOutput` out.

The vision model reads the page (prompts/reader.md). Everything it returns is then checked in
plain code, because a model's confidence is not proof:

- dates must be real Gregorian dates in a believable range; day-first `15/01/2027` and
  Arabic-Indic digits are converted, anything else (a Hijri date, a smudge) becomes "not read";
- an expiry before the issue date, or decades away (as in "valid until 2099"), is marked unsure;
- every field the type needs is present, extra keys are dropped, unknown types become `other`.

When the two dates don't fit together, the model gets one more, closer look at only those dates
(a single misread digit is the usual cause), and its new reading is checked the same way.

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

from PIL import Image, ImageFilter, ImageOps, ImageStat
from pydantic import BaseModel, ValidationError

from app.agents.schemas import DATE_FIELDS, REQUIRED_FIELDS, DocType, FieldReading, ReaderOutput
from app.gateway import GatewayError, GatewayResult, ModelGateway, image_part

PROMPT = (Path(__file__).parent / "prompts" / "reader.md").read_text(encoding="utf-8")
MAX_SIDE_PX = 2000  # enough for small print; keeps the request well under provider limits
PDF_DPI = 200
UNSURE = 0.5  # confidence given to a value the code doubts; below the 0.80 threshold
LONGEST_VALIDITY_YEARS = 15  # no UAE life-admin document runs longer (passports: 10)
# Documents with a fixed term. UAE health insurance is issued for one year (a little more
# allows for a late start date).
MAX_VALIDITY_DAYS = {DocType.HEALTH_INSURANCE: 400}
AMOUNT_FIELDS = {"annual_rent_aed"}  # stored as digits: "AED 85,000.00" -> "85000"

# Reasons check() gives when the two dates don't fit together. Those are worth a second, closer
# look at just the dates: usually one digit was misread (Arabic ٤ and ٦, or 1 and 7).
TOO_LONG = "longer than such a document is ever valid"
ISSUE_NOT_BEFORE = "issue date is not before the expiry date"
EXPIRY_NOT_AFTER = "expiry date is not after the issue date"
DATE_CONFLICTS = {TOO_LONG, ISSUE_NOT_BEFORE, EXPIRY_NOT_AFTER}
RECHECK_PROMPT = """Your issue_date {issue!r} and expiry_date {expiry!r} cannot both be right:
{problem}. Look again, closely, at only these two dates on the document, digit by digit.
Arabic-Indic digits: ٠=0 ١=1 ٢=2 ٣=3 ٤=4 ٥=5 ٦=6 ٧=7 ٨=8 ٩=9 (٤ and ٦, ٢ and ٣ are easy to confuse).
If the document prints a date in both Arabic and English digits, compare the two.
Do not change a date to make them fit; read what is printed. If you cannot tell, set value to null.
Reply with only this JSON object:
{{"issue_date": {{"value": "YYYY-MM-DD or null", "confidence": 0.0, "unreadable_reason": null}},
 "expiry_date": {{"value": "YYYY-MM-DD or null", "confidence": 0.0, "unreadable_reason": null}}}}"""

# Photo quality, checked in code (measured on the eval photos: normal ones have sharpness 400+
# and under 1% blown-out pixels; the blurred one 56, the glare one 6%, the tiny one 208 px).
MIN_SIDE_PX = 400
QUALITY_SIDE_PX = 1000
MIN_SHARPNESS = 150.0
GLARE_LEVEL = 253  # pixel value counted as blown out
GLARE_SHARE = 0.03  # of the photo
PAPER_SHARE = 0.5  # more than this blown out: a white scan, not a reflection
TOO_SMALL = "photo too small to read reliably"
BLURRED = "photo is blurred"
GLARE = "glare on the photo"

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


def photo_issues(jpeg: bytes) -> list[str]:
    """Problems with the photo itself that a model reading it may not admit to.

    - too small: a phone photo of a card is well over 400 px on its short side;
    - blurred: little fine detail (variance of the Laplacian) once the photo is ~1000 px wide;
    - glare: a reflection blows a patch out to pure white while the paper stays below that.
      A scan whose whole page is pure white is not glare, so the paper level is checked first.
    """
    image = Image.open(io.BytesIO(jpeg)).convert("L")
    issues: list[str] = []
    if min(image.size) < MIN_SIDE_PX:
        issues.append(TOO_SMALL)
    probe = image.copy()
    probe.thumbnail((QUALITY_SIDE_PX, QUALITY_SIDE_PX))
    edges = probe.filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], 1, 128))
    if ImageStat.Stat(edges).var[0] < MIN_SHARPNESS:
        issues.append(BLURRED)
    histogram = probe.histogram()
    pixels = sum(histogram)
    blown = sum(histogram[GLARE_LEVEL:]) / pixels
    paper_clipped = sum(histogram[GLARE_LEVEL:]) >= PAPER_SHARE * pixels
    if blown >= GLARE_SHARE and not paper_clipped:
        issues.append(GLARE)
    return issues


def apply_photo_issues(output: ReaderOutput, issues: list[str]) -> ReaderOutput:
    """A poor photo never gives a confirmed expiry date: the user checks it. Glare can hide
    any digit, so it also asks for a new photo."""
    fields = dict(output.fields)
    expiry = fields.get("expiry_date")
    if expiry is not None and expiry.value:
        fields["expiry_date"] = _doubt(expiry, "; ".join(issues))
    return output.model_copy(
        update={"fields": fields, "retake_needed": output.retake_needed or GLARE in issues}
    )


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
            fields["issue_date"] = _doubt(issue, TOO_LONG)
            fields["expiry_date"] = _doubt(fields["expiry_date"], TOO_LONG)
        if issue and issue.value and date.fromisoformat(issue.value) >= expiry_date:
            fields["issue_date"] = _doubt(issue, ISSUE_NOT_BEFORE)
            fields["expiry_date"] = _doubt(fields["expiry_date"], EXPIRY_NOT_AFTER)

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
    result = _read_dates_again_if_needed(gateway, messages, output, run, today)
    issues = [] if mime == "application/pdf" else photo_issues(jpeg)
    if issues:
        result.output = apply_photo_issues(result.output, issues)
    return result


def _read_dates_again_if_needed(
    gateway: ModelGateway,
    messages: list[dict],
    output: ReaderOutput,
    run: GatewayResult,
    today: date,
) -> ReadResult:
    checked = check(output, today)
    conflict = next(
        (
            checked.fields[f].unreadable_reason
            for f in ("issue_date", "expiry_date")
            if f in checked.fields and checked.fields[f].unreadable_reason in DATE_CONFLICTS
        ),
        None,
    )
    if conflict is None:
        return ReadResult(output=checked, run=run)
    return _recheck_dates(gateway, messages, output, checked, conflict, run, today)


class _Dates(BaseModel):
    issue_date: FieldReading | None = None
    expiry_date: FieldReading | None = None


def _recheck_dates(
    gateway: ModelGateway,
    messages: list[dict],
    first: ReaderOutput,
    checked: ReaderOutput,
    problem: str,
    run: GatewayResult,
    today: date,
) -> ReadResult:
    """One more look at just the two dates. The new reading goes through check() again, so a
    second misread is still asked about; if the second call fails, the first answer stands."""
    ask = RECHECK_PROMPT.format(
        issue=checked.fields["issue_date"].value,
        expiry=checked.fields["expiry_date"].value,
        problem=problem,
    )
    try:
        dates, second = gateway.chat_json(
            "reader",
            [
                *messages,
                {"role": "assistant", "content": first.model_dump_json()},
                {"role": "user", "content": ask},
            ],
            _Dates,
        )
    except (GatewayError, ValueError, ValidationError):
        return ReadResult(output=checked, run=run)
    fields = dict(first.fields)
    for name in ("issue_date", "expiry_date"):
        if (reading := getattr(dates, name)) is not None:
            fields[name] = reading
    rechecked = check(first.model_copy(update={"fields": fields}), today)
    combined = GatewayResult(
        text=second.text,
        provider=second.provider,
        model=second.model,
        tokens_in=run.tokens_in + second.tokens_in,
        tokens_out=run.tokens_out + second.tokens_out,
        latency_ms=run.latency_ms + second.latency_ms,
        attempts=run.attempts + second.attempts,
        cost_aed=run.cost_aed + second.cost_aed,
    )
    return ReadResult(output=rechecked, run=combined)
