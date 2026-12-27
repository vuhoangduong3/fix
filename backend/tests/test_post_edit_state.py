"""Kiểm thử DR11: không cho phép chủ bài sửa nội dung/ảnh bài đăng khi đang bàn giao (reserved)
hoặc đã trao (given), bảo toàn lịch sử trao nhận & đánh giá, và khóa dòng FOR UPDATE tránh TOCTOU.
"""
import threading

import psycopg
from psycopg.rows import dict_row

from app.core.errors import ApiError
from app.posts import service as posts_service
from app.posts.schemas import PostUpdateRequest
from app.receive_requests import service as requests_service
from tests.conftest import schema_conninfo


def _setup_accepted(client, make_user, post_payload):
    owner, oh = make_user(full_name="Chủ Bài")
    receiver, rh = make_user(full_name="Người Nhận")
    post = client.post("/api/posts", json=post_payload, headers=oh).json()["post"]
    req = client.post(
        f"/api/posts/{post['id']}/requests",
        json={"receiveMethod": "direct", "message": "Em xin nhận món đồ này"},
        headers=rh,
    ).json()["request"]
    accepted = client.patch(f"/api/requests/{req['id']}/accept", headers=oh)
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    return owner, oh, receiver, rh, body["post"], body["handover"]


def test_cannot_update_reserved_post(client, make_user, post_payload):
    """Bài đang reserved (đang bàn giao): cấm sửa nội dung/ảnh để tránh đánh tráo hàng."""
    _, oh, _, _, post, _ = _setup_accepted(client, make_user, post_payload)
    orig_title = post["title"]
    orig_image = post["imageUrl"]

    res = client.patch(
        f"/api/posts/{post['id']}",
        json={"title": "Cục gạch cũ thay thế", "imageUrl": "https://example.com/fake.jpg"},
        headers=oh,
    )
    assert res.status_code == 409, res.text
    assert res.json() == {"message": posts_service.CANNOT_UPDATE_RESERVED}

    after = client.get(f"/api/posts/{post['id']}").json()["post"]
    assert after["title"] == orig_title
    assert after["imageUrl"] == orig_image
    assert after["status"] == "reserved"


def test_cannot_update_given_post_preserves_history_and_reviews(client, make_user, post_payload):
    """Bài đã given: cấm sửa để bảo toàn lịch sử trao nhận và đánh giá công khai."""
    owner, oh, _, rh, post, handover = _setup_accepted(client, make_user, post_payload)
    orig_title = post["title"]
    orig_image = post["imageUrl"]

    comp = client.patch(f"/api/handovers/{handover['id']}/complete", headers=oh)
    assert comp.status_code == 200, comp.text
    rev = client.post(
        f"/api/handovers/{handover['id']}/reviews",
        json={"rating": 5, "comment": "Đồ rất tốt!"},
        headers=rh,
    )
    assert rev.status_code == 201, rev.text

    res = client.patch(
        f"/api/posts/{post['id']}",
        json={"title": "Nội dung giả mạo sau trao", "imageUrl": "https://example.com/spam.jpg"},
        headers=oh,
    )
    assert res.status_code == 409, res.text
    assert res.json() == {"message": posts_service.CANNOT_UPDATE_GIVEN}

    history = client.get("/api/users/me/handovers", headers=rh).json()["data"]
    assert any(h["post"]["id"] == post["id"] and h["post"]["title"] == orig_title and h["post"]["imageUrl"] == orig_image for h in history)

    reviews = client.get(f"/api/users/{owner['id']}/reviews", headers=rh).json()["data"]
    assert any(r["post"]["id"] == post["id"] and r["post"]["title"] == orig_title and r["post"]["imageUrl"] == orig_image for r in reviews)


def test_can_update_post_again_after_handover_cancelled(client, make_user, post_payload):
    """Khi hủy bàn giao và bài quay lại available thì chủ bài lại sửa được bình thường."""
    _, oh, _, _, post, handover = _setup_accepted(client, make_user, post_payload)

    cancel = client.patch(f"/api/handovers/{handover['id']}/cancel", headers=oh)
    assert cancel.status_code == 200 and cancel.json()["post"]["status"] == "available"

    res = client.patch(
        f"/api/posts/{post['id']}",
        json={"title": "Tiêu đề đã cập nhật sau khi mở lại"},
        headers=oh,
    )
    assert res.status_code == 200, res.text
    assert res.json()["post"]["title"] == "Tiêu đề đã cập nhật sau khi mở lại"


def test_concurrent_update_and_accept_respects_state_lock(client, make_user, post_payload):
    """update_post chạy đồng thời với accept_request được tuần tự hóa bằng FOR UPDATE."""
    owner, oh = make_user(full_name="Chủ Bài Race")
    _, rh = make_user(full_name="Người Nhận Race")
    post = client.post("/api/posts", json=post_payload, headers=oh).json()["post"]
    req = client.post(
        f"/api/posts/{post['id']}/requests",
        json={"receiveMethod": "direct"},
        headers=rh,
    ).json()["request"]

    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}

    def do_accept():
        with psycopg.connect(schema_conninfo(), autocommit=True, row_factory=dict_row, prepare_threshold=None) as conn:
            barrier.wait()
            requests_service.accept_request(conn, owner, req["id"])
            outcomes["accept"] = "ok"

    def do_update():
        with psycopg.connect(schema_conninfo(), autocommit=True, row_factory=dict_row, prepare_threshold=None) as conn:
            barrier.wait()
            try:
                posts_service.update_post(conn, owner, post["id"], PostUpdateRequest(title="Tiêu đề sửa đồng thời"))
                outcomes["update"] = "ok"
            except ApiError as err:
                outcomes["update"] = f"error:{err.status_code}"

    t1 = threading.Thread(target=do_accept)
    t2 = threading.Thread(target=do_update)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert outcomes.get("accept") == "ok"
    assert outcomes.get("update") in ("ok", "error:409")
    final_post = client.get(f"/api/posts/{post['id']}").json()["post"]
    assert final_post["status"] == "reserved"
    # Sau khi đã reserved, mọi lần sửa tiếp theo bắt buộc phải bị chặn 409
    late = client.patch(f"/api/posts/{post['id']}", json={"title": "Sửa trễ sau khi reserved"}, headers=oh)
    assert late.status_code == 409
