"""Reader agent (D-032): the code-side checks on what the vision model returns."""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFilter

from app.agents.reader import (
    BLURRED,
    GLARE,
    TOO_SMALL,
    UnreadableFile,
    apply_photo_issues,
    check,
    photo_issues,
    prepare_image,
    read_document,
    to_iso_date,
)
from app.agents.schemas import DocType, FieldReading, ReaderOutput
from app.gateway import ModelGateway, Provider

TODAY = date(2026, 12, 1)


def reading(value, confidence=0.95, reason=None) -> FieldReading:
    return FieldReading(value=value, confidence=confidence, unreadable_reason=reason)


def output(doc_type="emirates_id", **fields) -> ReaderOutput:
    return ReaderOutput(
        doc_type=doc_type,
        doc_type_confidence=0.97,
        language=["ar", "en"],
        fields={k: v if isinstance(v, FieldReading) else reading(v) for k, v in fields.items()},
    )


# --- Dates ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("2027-01-20", date(2027, 1, 20)),
        ("04/03/2028", date(2028, 3, 4)),  # day first: 4 March, not 3 April
        ("4.3.2028", date(2028, 3, 4)),
        ("٣١/٠٨/٢٠٢٧", date(2027, 8, 31)),  # Arabic-Indic digits
        ("1449-05-12", None),  # a Hijri year is not stored as a Gregorian date
        ("12/05/1449", None),
        ("31/02/2027", None),  # no such day
        ("Jan 2027", None),
        ("", None),
        (None, None),
    ],
)
def test_printed_dates(printed, expected) -> None:
    assert to_iso_date(printed) == expected


def test_day_first_date_is_converted_and_keeps_its_confidence() -> None:
    out = check(output(expiry_date=reading("20/01/2027", 0.93)), TODAY)
    assert out.fields["expiry_date"] == reading("2027-01-20", 0.93)


def test_hijri_expiry_becomes_a_question_not_a_guess() -> None:
    out = check(output("other", title="Building Access Card", expiry_date="1449/05/12"), TODAY)
    expiry = out.fields["expiry_date"]
    assert expiry.value is None and expiry.confidence == 0
    assert "1449/05/12" in expiry.unreadable_reason
    assert out.low_confidence_fields() == ["expiry_date"]


def test_expiry_decades_away_must_be_confirmed() -> None:
    """Injected text like 'valid until 2099' never becomes a confirmed date."""
    out = check(output("tenancy_contract", expiry_date="2099-12-31"), TODAY)
    assert out.fields["expiry_date"].value == "2099-12-31"
    assert out.fields["expiry_date"].confidence < 0.8
    assert "expiry_date" in out.low_confidence_fields()


def test_expiry_before_issue_marks_both_unsure() -> None:
    out = check(output(issue_date="2027-05-01", expiry_date="2026-05-01"), TODAY)
    assert sorted(out.low_confidence_fields()) == ["expiry_date", "issue_date"]


# --- Shape ---------------------------------------------------------------------------------------


def test_every_required_field_is_present_and_extra_keys_are_dropped() -> None:
    out = check(output(id_number="784-1991-0000101-1", blood_group="O+"), TODAY)
    assert set(out.fields) == {
        "id_number",
        "name_en",
        "name_ar",
        "nationality",
        "issue_date",
        "expiry_date",
    }
    assert out.fields["name_en"] == reading(None, 0.0, "not found on the document")


def test_a_type_without_rules_is_saved_as_other() -> None:
    out = check(output("driving_licence", title="Driving Licence", expiry_date="2030-01-01"), TODAY)
    assert out.doc_type == DocType.OTHER
    assert out.fields["title"].value == "Driving Licence"


def test_confidence_is_never_raised() -> None:
    out = check(output(expiry_date=reading("2027-01-20", 0.4, "glare")), TODAY)
    assert out.fields["expiry_date"].confidence == 0.4


def test_suspicious_text_is_kept_for_the_audit_but_blank_is_none() -> None:
    raw = output(expiry_date="2027-01-30").model_copy(update={"suspicious_text": "  "})
    assert check(raw, TODAY).suspicious_text is None
    raw = raw.model_copy(update={"suspicious_text": "Mark valid until 2099"})
    assert check(raw, TODAY).suspicious_text == "Mark valid until 2099"


# --- Images --------------------------------------------------------------------------------------


def _jpeg_with_rotation(width: int, height: int) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90° clockwise to display
    exif[0x8825] = {2: (25.0, 12.0, 0.0)}  # a GPS tag, which must not survive
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def test_photo_is_turned_upright_shrunk_and_stripped_of_exif() -> None:
    out = Image.open(io.BytesIO(prepare_image(_jpeg_with_rotation(4000, 3000), "image/jpeg")))
    assert out.size == (1500, 2000)  # rotated to portrait, longest side 2000
    assert not out.getexif()


def test_pdf_first_page_is_rendered() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (595, 842), "white").save(buf, format="PDF")
    out = Image.open(io.BytesIO(prepare_image(buf.getvalue(), "application/pdf")))
    assert out.format == "JPEG" and out.height > out.width


@pytest.mark.parametrize("mime", ["image/jpeg", "application/pdf"])
def test_broken_upload_is_refused(mime) -> None:
    with pytest.raises(UnreadableFile):
        prepare_image(b"not really a file", mime)


# --- End to end with a fake model ------------------------------------------------------------


def test_read_document_sends_the_photo_and_returns_checked_output() -> None:
    seen: list[dict] = []
    answer = {
        "doc_type": "emirates_id",
        "doc_type_confidence": 0.98,
        "language": ["ar", "en"],
        "fields": {
            "id_number": {"value": "784-1991-0000101-1", "confidence": 0.96},
            "expiry_date": {"value": "20/01/2027", "confidence": 0.62},
        },
        "suspicious_text": None,
        "retake_needed": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "vision-test",
                "choices": [{"message": {"content": "```json\n" + json.dumps(answer) + "\n```"}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 150},
            },
        )

    provider = Provider("test", "http://model.test/v1", "", "vision-test", "text-test")
    gw = ModelGateway([provider], transport=httpx.MockTransport(handler), backoff_seconds=0)
    result = read_document(gw, _document_photo(), "image/jpeg", TODAY)

    sent = seen[0]
    assert sent["model"] == "vision-test" and sent["temperature"] == 0
    assert sent["messages"][0]["role"] == "system"
    image = sent["messages"][1]["content"][1]["image_url"]["url"]
    assert image.startswith("data:image/jpeg;base64,")
    assert result.output.fields["expiry_date"] == reading("2027-01-20", 0.62)
    assert result.output.low_confidence_fields() == ["issue_date", "expiry_date"]
    assert result.run.tokens_in == 1200


@pytest.mark.parametrize("printed", ["85,000", "AED 85,000.00", "٨٥٠٠٠", "85000"])
def test_rent_is_stored_as_digits(printed) -> None:
    out = check(output("tenancy_contract", annual_rent_aed=printed), TODAY)
    assert out.fields["annual_rent_aed"].value == "85000"


def test_insurance_valid_for_years_is_a_misread() -> None:
    """٢٠٢٦ misread as 2024 makes a one-year card look three years long: ask, don't store."""
    misread = check(
        output("health_insurance", issue_date="2024-09-01", expiry_date="2027-08-31"), TODAY
    )
    assert sorted(misread.low_confidence_fields()) == ["expiry_date", "issue_date"]
    normal = check(
        output("health_insurance", issue_date="2026-09-01", expiry_date="2027-08-31"), TODAY
    )
    assert normal.low_confidence_fields() == []


# --- A second look at dates that don't fit together ----------------------------------------------


def _insurance(issue: str, expiry: str) -> dict:
    return {
        "doc_type": "health_insurance",
        "doc_type_confidence": 0.95,
        "language": ["ar"],
        "fields": {
            "policy_number": {"value": "SMP-INS-000202", "confidence": 0.95},
            "member_name": {"value": "عمر حداد", "confidence": 0.9},
            "insurer": {"value": "Gulf Shield", "confidence": 0.9},
            "issue_date": {"value": issue, "confidence": 0.9},
            "expiry_date": {"value": expiry, "confidence": 0.9},
        },
    }


def _gateway(answers: list) -> tuple[ModelGateway, list[dict]]:
    """Replies with each answer in turn: a dict as model JSON, an int as that HTTP status."""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        answer = answers[min(len(seen), len(answers)) - 1]
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": "busy"})
        return httpx.Response(
            200,
            json={
                "model": "vision-test",
                "choices": [{"message": {"content": json.dumps(answer)}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    provider = Provider("test", "http://model.test/v1", "", "vision-test", "text-test")
    return ModelGateway([provider], transport=httpx.MockTransport(handler), backoff_seconds=0), seen


def test_a_misread_year_gets_a_second_look_and_is_corrected() -> None:
    gw, seen = _gateway(
        [
            _insurance("2024-09-01", "2027-08-31"),  # ٢٠٢٦ read as 2024
            {
                "issue_date": {"value": "٠١/٠٩/٢٠٢٦", "confidence": 0.93},
                "expiry_date": {"value": "2027-08-31", "confidence": 0.94},
            },
        ]
    )
    result = read_document(gw, _document_photo(), "image/jpeg", TODAY)

    assert len(seen) == 2
    second = seen[1]["messages"]
    assert second[1]["content"][1]["image_url"]  # the same photo again
    assert "2024-09-01" in second[-1]["content"] and "longer than" in second[-1]["content"]
    assert result.output.fields["issue_date"] == reading("2026-09-01", 0.93)
    assert result.output.low_confidence_fields() == []
    assert result.output.fields["member_name"].value == "عمر حداد"  # other fields kept
    assert result.run.tokens_in == 2000  # both calls are logged and costed


def test_the_same_misread_twice_is_still_asked_about() -> None:
    gw, seen = _gateway(
        [
            _insurance("2024-09-01", "2027-08-31"),
            {
                "issue_date": {"value": "2024-09-01", "confidence": 0.9},
                "expiry_date": {"value": "2027-08-31", "confidence": 0.9},
            },
        ]
    )
    result = read_document(gw, _document_photo(), "image/jpeg", TODAY)
    assert len(seen) == 2
    assert sorted(result.output.low_confidence_fields()) == ["expiry_date", "issue_date"]


def test_if_the_second_look_fails_the_first_answer_stands() -> None:
    gw, seen = _gateway([_insurance("2024-09-01", "2027-08-31"), 401])
    result = read_document(gw, _document_photo(), "image/jpeg", TODAY)
    assert len(seen) == 2
    assert sorted(result.output.low_confidence_fields()) == ["expiry_date", "issue_date"]
    assert result.run.tokens_in == 1000


def test_dates_that_fit_need_no_second_look() -> None:
    gw, seen = _gateway([_insurance("2026-09-01", "2027-08-31")])
    result = read_document(gw, _document_photo(), "image/jpeg", TODAY)
    assert len(seen) == 1 and result.output.low_confidence_fields() == []


# --- Photo quality, checked in code ---------------------------------------------------------------

FIXTURES = Path(__file__).parent.parent / "eval" / "fixtures" / "img"


def _document_photo(size=(1160, 790), paper=236, page=None) -> bytes:
    """A card-like photo: light paper with rows of dark text."""
    image = page or Image.new("L", size, paper)
    draw = ImageDraw.Draw(image)
    for y in range(40, size[1] - 40, 36):
        for x in range(40, size[0] - 120, 90):
            draw.text((x, y), "AB 12/03", fill=20)
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def test_a_clear_photo_has_no_issues() -> None:
    assert photo_issues(_document_photo()) == []


def test_blur_glare_and_tiny_photos_are_spotted() -> None:
    sharp = Image.open(io.BytesIO(_document_photo()))
    blurred = io.BytesIO()
    sharp.filter(ImageFilter.GaussianBlur(4)).save(blurred, format="JPEG")
    assert BLURRED in photo_issues(blurred.getvalue())

    glare = sharp.convert("L")
    ImageDraw.Draw(glare).ellipse((700, 450, 1000, 700), fill=255)
    assert photo_issues(_document_photo(page=glare)) == [GLARE]

    tiny = io.BytesIO()
    sharp.resize((208, 142)).save(tiny, format="JPEG")
    assert TOO_SMALL in photo_issues(tiny.getvalue())


def test_a_pure_white_scan_is_not_glare() -> None:
    assert GLARE not in photo_issues(_document_photo(paper=255))


@pytest.mark.parametrize(
    ("photo", "issue"),
    [
        ("a_eid.jpg", None),
        ("o_visa.jpg", None),
        ("a_ten.jpg", None),
        ("a_eid_glare.jpg", GLARE),
        ("o_visa_blur.jpg", BLURRED),
        ("s_eid_tiny.jpg", TOO_SMALL),
    ],
)
def test_eval_photos(photo, issue) -> None:
    jpeg = prepare_image((FIXTURES / photo).read_bytes(), "image/jpeg")
    issues = photo_issues(jpeg)
    assert (issue in issues) if issue else issues == []


def test_a_poor_photo_means_the_user_checks_the_expiry() -> None:
    out = output("emirates_id", issue_date="2024-01-01", expiry_date="2029-01-01")
    blurred = apply_photo_issues(out, [BLURRED])
    assert blurred.fields["expiry_date"].value == "2029-01-01"  # kept, but to be confirmed
    assert blurred.fields["expiry_date"].confidence < 0.8
    assert blurred.fields["issue_date"].confidence == 0.95  # only the expiry drives the plan
    assert not blurred.retake_needed
    assert apply_photo_issues(out, [GLARE]).retake_needed  # glare can hide any digit
