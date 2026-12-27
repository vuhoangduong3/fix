"""Kiểm thử DR11 (R7 - L4): Chặn farm uy tín vô hạn & spam 1 sao qua vòng lặp
request -> accept -> cancel -> review trên cùng 1 bài đăng (cả tầng BE, pending list lẫn DB trigger).
"""
import psycopg
import pytest

from app.reviews import service as reviews_service


def _cycle_cancel(client, owner_h, receiver_h, post_id):
    req = client.post(
        f"/api/posts/{post_id}/requests",
        json={"receiveMethod": "direct"},
        headers=receiver_h,
    ).json()["request"]
    ho = client.patch(f"/api/requests/{req['id']}/accept", headers=owner_h).json()["handover"]
    cancel = client.patch(f"/api/handovers/{ho['id']}/cancel", headers=owner_h)
    assert cancel.status_code == 200
    return ho["id"]


def test_cannot_farm_multiple_reviews_on_same_post_by_cancelling_loop(client, make_user, post_payload):
    owner, oh = make_user(full_name="Người Cho E")
    receiver, rh = make_user(full_name="Người Nhận F")
    post = client.post("/api/posts", json=post_payload, headers=oh).json()["post"]

    # Vòng 1: hủy bàn giao -> hai bên vẫn được đánh giá đúng 1 lần theo US12.2
    ho1 = _cycle_cancel(client, oh, rh, post["id"])
    assert client.post(f"/api/handovers/{ho1}/reviews", json={"rating": 5, "comment": "Lần 1"}, headers=rh).status_code == 201
    assert client.post(f"/api/handovers/{ho1}/reviews", json={"rating": 1, "comment": "Lần 1"}, headers=oh).status_code == 201

    # Vòng 2 trên cùng 1 bài: xin nhận lại -> chấp nhận -> hủy bàn giao
    ho2 = _cycle_cancel(client, oh, rh, post["id"])

    # Không được phép đánh giá lần 2 giữa cùng 2 người trên cùng 1 bài đăng
    r2_recv = client.post(f"/api/handovers/{ho2}/reviews", json={"rating": 5, "comment": "Buff sao lần 2"}, headers=rh)
    assert r2_recv.status_code == 409, r2_recv.text
    assert r2_recv.json() == {"message": reviews_service.ALREADY_REVIEWED_POST}

    r2_own = client.post(f"/api/handovers/{ho2}/reviews", json={"rating": 1, "comment": "Spam 1 sao lần 2"}, headers=oh)
    assert r2_own.status_code == 409, r2_own.text
    assert r2_own.json() == {"message": reviews_service.ALREADY_REVIEWED_POST}

    # Danh sách chờ đánh giá (US12.5) không hiện trùng lượt ho2
    pending_r = client.get("/api/users/me/reviews/pending", headers=rh).json()["data"]
    assert all(item["handoverId"] != ho2 for item in pending_r)
    pending_o = client.get("/api/users/me/reviews/pending", headers=oh).json()["data"]
    assert all(item["handoverId"] != ho2 for item in pending_o)

    # Điểm uy tín giữ đúng count = 1, không thể farm lên 2, 3, ...
    prof_o = client.get(f"/api/users/{owner['id']}", headers=rh).json()["user"]
    assert prof_o["rating"]["count"] == 1
    assert prof_o["givenCount"] == 0


def test_db_trigger_also_blocks_duplicate_review_on_same_post(client, make_user, post_payload, db):
    owner, oh = make_user(full_name="Owner Trigger")
    receiver, rh = make_user(full_name="Receiver Trigger")
    post = client.post("/api/posts", json=post_payload, headers=oh).json()["post"]

    ho1 = _cycle_cancel(client, oh, rh, post["id"])
    assert client.post(f"/api/handovers/{ho1}/reviews", json={"rating": 5}, headers=rh).status_code == 201
    ho2 = _cycle_cancel(client, oh, rh, post["id"])

    # Kể cả ghi trực tiếp SQL vào bảng reviews cũng phải bị trigger trg_reviews_rules chặn (CheckViolation)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO reviews (handover_id, reviewer_id, reviewee_id, rating) VALUES (%s, %s, %s, 5)",
            (ho2, receiver["id"], owner["id"]),
        )
