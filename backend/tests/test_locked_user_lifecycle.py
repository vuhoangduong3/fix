"""Kiểm thử DR11 (R10 - L4): Bảo vệ vòng đời giao dịch xuyên 4 module khi tài khoản bị Admin khóa.
- Khóa user B tự động hủy các yêu cầu pending của B -> chủ bài A xóa được bài, không bị kẹt 409.
- accept_request chặn chấp nhận yêu cầu từ tài khoản bị khóa (409).
- get_contact chặn lộ PII (email/SĐT/địa chỉ) khi đối phương đã bị khóa (409).
- complete_handover chặn chốt bàn giao với tài khoản đã bị khóa (409), không auto-reject người vô tội & không tăng givenCount/receivedCount.
- Vẫn giữ nguyên quyền hủy bàn giao hiện có (cancel_handover -> 200) theo test_admin.py / E2E-04.
"""
from app.handovers import service as handovers_service
from app.receive_requests import service as requests_service

LOCK_REASON = {"reason": "Tài khoản vi phạm quy định cộng đồng"}


def test_lock_user_cancels_pending_requests_and_unblocks_owner_delete(client, make_user, post_payload):
    _, admin_h = make_user(role="admin", full_name="Admin")
    _, owner_h = make_user(full_name="Chủ Bài A")
    bad_user, bad_h = make_user(full_name="Người Xin B")

    post = client.post("/api/posts", json=post_payload, headers=owner_h).json()["post"]
    req = client.post(
        f"/api/posts/{post['id']}/requests",
        json={"receiveMethod": "direct", "message": "Em xin đồ"},
        headers=bad_h,
    ).json()["request"]

    lock_res = client.patch(f"/api/admin/users/{bad_user['id']}/lock", json=LOCK_REASON, headers=admin_h)
    assert lock_res.status_code == 200

    # Chủ bài A không bị yêu cầu của tài khoản bị khóa chặn xóa bài nữa
    del_res = client.delete(f"/api/posts/{post['id']}", headers=owner_h)
    assert del_res.status_code == 204, del_res.text

    # Yêu cầu của B không còn ở trạng thái pending
    reqs = client.get(f"/api/posts/{post['id']}/requests", headers=owner_h)
    assert reqs.status_code == 404  # bài đã soft-delete


def test_cannot_accept_request_from_locked_requester(client, make_user, post_payload, db):
    _, admin_h = make_user(role="admin", full_name="Admin")
    _, owner_h = make_user(full_name="Chủ Bài A")
    bad_user, bad_h = make_user(full_name="Người Xin B")

    post = client.post("/api/posts", json=post_payload, headers=owner_h).json()["post"]
    req = client.post(
        f"/api/posts/{post['id']}/requests",
        json={"receiveMethod": "direct"},
        headers=bad_h,
    ).json()["request"]

    # Giả lập cả trường hợp tài khoản bị khóa trực tiếp (hoặc race condition) khi request còn pending
    db.execute(
        "UPDATE users SET status = 'locked', locked_at = now(), lock_reason = 'Vi phạm' WHERE id = %s",
        (bad_user["id"],),
    )

    acc = client.patch(f"/api/requests/{req['id']}/accept", headers=owner_h)
    assert acc.status_code == 409, acc.text
    assert acc.json() == {"message": requests_service.REQUESTER_LOCKED}
    assert client.get(f"/api/posts/{post['id']}").json()["post"]["status"] == "available"


def test_locked_partner_blocks_contact_pii_and_complete_but_allows_cancel(client, make_user, post_payload):
    _, admin_h = make_user(role="admin", full_name="Admin")
    owner, owner_h = make_user(full_name="Chủ Bài A")
    receiver, receiver_h = make_user(full_name="Người Nhận B")
    _, innocent_h = make_user(full_name="Người Vô Tội C")

    # Cập nhật PII cho receiver để kiểm tra không bị lộ sau khi bị khóa
    client.patch(
        "/api/users/me",
        json={"phone": "0981234567", "address": "123 Cầu Giấy, Hà Nội"},
        headers=receiver_h,
    )

    post = client.post("/api/posts", json=post_payload, headers=owner_h).json()["post"]
    req_b = client.post(
        f"/api/posts/{post['id']}/requests", json={"receiveMethod": "direct"}, headers=receiver_h
    ).json()["request"]
    req_c = client.post(
        f"/api/posts/{post['id']}/requests", json={"receiveMethod": "direct"}, headers=innocent_h
    ).json()["request"]

    handover = client.patch(f"/api/requests/{req_b['id']}/accept", headers=owner_h).json()["handover"]

    # Admin khóa receiver B khi đang trong quá trình bàn giao
    assert client.patch(f"/api/admin/users/{receiver['id']}/lock", json=LOCK_REASON, headers=admin_h).status_code == 200

    # 1. Không lộ PII (email/SĐT/địa chỉ) của tài khoản đã bị khóa
    contact_res = client.get(f"/api/handovers/{handover['id']}/contact", headers=owner_h)
    assert contact_res.status_code == 409, contact_res.text
    assert contact_res.json() == {"message": handovers_service.PARTNER_LOCKED_CONTACT}

    # 2. Không cho chốt bàn giao thành công với tài khoản bị khóa (bảo vệ người vô tội C & thống kê uy tín)
    comp_res = client.patch(f"/api/handovers/{handover['id']}/complete", headers=owner_h)
    assert comp_res.status_code == 409, comp_res.text
    assert comp_res.json() == {"message": handovers_service.RECEIVER_LOCKED_COMPLETE}

    # Yêu cầu của C vẫn pending, chưa bị auto-reject; givenCount vẫn là 0
    c_reqs = client.get("/api/users/me/requests", headers=innocent_h).json()["data"]
    assert any(r["id"] == req_c["id"] and r["status"] == "pending" for r in c_reqs)
    assert client.get(f"/api/users/{owner['id']}", headers=owner_h).json()["user"]["givenCount"] == 0

    # 3. Chủ bài A vẫn hủy được bàn giao để mở lại bài và xét duyệt cho C (giữ đúng E2E-04)
    cancel_res = client.patch(f"/api/handovers/{handover['id']}/cancel", headers=owner_h)
    assert cancel_res.status_code == 200 and cancel_res.json()["post"]["status"] == "available"
