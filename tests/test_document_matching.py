"""D-053 through the API: repeats, renewals and conflicts, and the plan only uses current ones."""

from __future__ import annotations

from tests.test_api import self_person

VISA = {
    "type": "residence_visa",
    "fields": {"file_number": "201/2025/0000101"},
    "issue_date": "2025-01-16",
    "expiry_date": "2027-01-15",
    "confidence": {"issue_date": 0.97, "expiry_date": 0.95},
}


def save(user, **changes):
    return user.post("/documents", json={**VISA, "person_id": self_person(user), **changes})


def test_the_same_document_twice_is_saved_once(new_user) -> None:
    user = new_user()
    first = save(user).json()
    again = save(user, fields={"file_number": "201-2025-0000101"})
    assert again.status_code == 201
    assert again.json()["id"] == first["id"]
    assert again.json()["match"]["kind"] == "duplicate"
    assert len(user.get("/documents").json()) == 1


def test_a_renewal_archives_the_old_one(new_user) -> None:
    user = new_user()
    old = save(user).json()
    new = save(user, issue_date="2027-01-10", expiry_date="2029-01-09").json()
    assert new["status"] == "confirmed" and new["match"]["kind"] == "replaced"
    assert new["match"]["other_ids"] == [old["id"]]
    assert [x["id"] for x in user.get("/documents").json()] == [new["id"]]
    archived = user.get("/documents", params={"include_archived": True}).json()
    assert {x["id"]: x["status"] for x in archived}[old["id"]] == "archived"


def test_an_old_copy_is_kept_out_of_the_way(new_user) -> None:
    user = new_user()
    current = save(user).json()
    old = save(user, issue_date="2023-01-16", expiry_date="2025-01-15").json()
    assert old["status"] == "archived" and old["match"]["kind"] == "older"
    assert [x["id"] for x in user.get("/documents").json()] == [current["id"]]


def test_disagreeing_copies_are_flagged_until_the_user_keeps_one(new_user) -> None:
    user = new_user()
    first = save(user).json()
    second = save(user, expiry_date="2027-07-15").json()
    assert second["status"] == "conflict" and second["match"]["kind"] == "conflict"
    statuses = {x["id"]: x["status"] for x in user.get("/documents").json()}
    assert statuses == {first["id"]: "conflict", second["id"]: "conflict"}

    # Neither is planned while they disagree.
    plan = user.post("/plan/refresh").json()
    assert not plan or not any(
        a["payload"].get("doc_type") == "residence_visa" for a in plan["actions"]
    )

    kept = user.post(f"/documents/{first['id']}/keep")
    assert kept.status_code == 200 and kept.json()["status"] == "confirmed"
    assert [x["id"] for x in user.get("/documents").json()] == [first["id"]]
    plan = user.post("/plan/refresh").json()
    assert any(a["payload"].get("doc_type") == "residence_visa" for a in plan["actions"])

    assert user.post(f"/documents/{first['id']}/keep").status_code == 409  # already settled


def test_an_unsure_document_is_matched_when_confirmed(new_user) -> None:
    user = new_user()
    first = save(user).json()
    unsure = save(user, confidence={"issue_date": 0.97, "expiry_date": 0.5}).json()
    assert unsure["status"] == "needs_confirmation" and unsure.get("match") is None
    confirmed = user.post(f"/documents/{unsure['id']}/confirm", json={"expiry_date": "2027-01-15"})
    assert (
        confirmed.json()["id"] == first["id"] and confirmed.json()["match"]["kind"] == "duplicate"
    )
    assert len(user.get("/documents").json()) == 1


def test_other_people_and_other_users_are_never_matched(new_user) -> None:
    alice, badr = new_user(), new_user()
    save(alice)
    theirs = save(badr).json()
    assert theirs.get("match") is None and theirs["status"] == "confirmed"
    assert badr.post(f"/documents/{theirs['id']}/keep").status_code == 409
    assert alice.post(f"/documents/{theirs['id']}/keep").status_code == 404
