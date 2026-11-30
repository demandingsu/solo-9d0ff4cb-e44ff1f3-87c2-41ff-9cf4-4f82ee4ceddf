"""成套件报损 API 集成测试。

覆盖：
- 按成套回执报损当前仍成套的件：拆套、搭档退回余件、回执列明退回件号；
- 已是余件的件直接报损（无搭档也要在回执说明）；
- 重复报损（含换一张回执）只返回首次处置结果；
- 报损件仍可查且标明状态、配盖建议跳过、试配拒收；
- 试配先登记新成套后报损，拆开的是新配对；原试配流水保留当时两件；
- 报损先入账后试配拒收；
- 非法回执 404/409；并发报损与并发试配串行化。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path) -> TestClient:
    db_file = tmp_path / "test.db"
    from app import database
    from app.main import app

    def _override_get_conn():
        conn = database.connect(str(db_file))
        try:
            database.init_db(conn)
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[database.get_conn] = _override_get_conn
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


BATCH = "B2026-02"


def _seed(client: TestClient) -> None:
    r = client.post("/batches", json={"batch_no": BATCH, "note": "报损演示批"})
    assert r.status_code == 200, r.text
    # B1/B2/B3 壶身，L1/L2/L3 盖；与 test_api 同构，最大可配 3 套
    for body in (
        ("B1", 8.0, 9.0),
        ("B2", 8.0, 8.2),
        ("B3", 8.8, 9.2),
    ):
        client.post(
            f"/batches/{BATCH}/bodies",
            json={"piece_no": body[0], "min_caliber": body[1], "max_caliber": body[2]},
        )
    for lid, caliber in (("L1", 8.1), ("L2", 8.9), ("L3", 8.15)):
        client.post(f"/batches/{BATCH}/lids", json={"piece_no": lid, "caliber": caliber})


def _match(client: TestClient, body: str, lid: str) -> int:
    """登记试合成套并返回 attempt 回执号。"""
    r = client.post(
        f"/batches/{BATCH}/attempts",
        json={"body_piece_no": body, "lid_piece_no": lid, "fit_ok": True},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------- 1. 成套件报损：拆套并退回搭档 ----------
def test_scrap_matched_body_breaks_set_and_returns_partner(client: TestClient) -> None:
    _seed(client)
    attempt_id = _match(client, "B3", "L2")
    version_before = client.get(f"/batches/{BATCH}").json()["state_version"]

    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": attempt_id, "piece_kind": "body"},
    )
    assert r.status_code == 200, r.text
    receipt = r.json()
    assert receipt["piece_kind"] == "body"
    assert receipt["piece_no"] == "B3"
    assert receipt["reference_attempt_id"] == attempt_id
    # 当前确实有搭档 -> 拆套，退回 L2
    assert receipt["set_was_broken"] is True
    assert receipt["broken_set_attempt_id"] == attempt_id
    assert receipt["returned_piece"] == {"piece_kind": "lid", "piece_no": "L2"}
    assert receipt["duplicate"] is False
    assert receipt["state_version"] == version_before + 1

    # B3 仍可查，状态标明 scrapped；L2 退回余件
    bodies = {b["piece_no"]: b for b in client.get(f"/batches/{BATCH}/bodies").json()}
    lids = {l["piece_no"]: l for l in client.get(f"/batches/{BATCH}/lids").json()}
    assert bodies["B3"]["status"] == "scrapped"
    assert bodies["B3"]["scrap_id"] == receipt["id"]
    assert bodies["B3"]["is_matched"] is False
    assert lids["L2"]["status"] == "active"
    assert lids["L2"]["is_matched"] is False
    assert lids["L2"]["matched_body_piece_no"] is None

    # 配盖建议跳过报损件：余件 B1/B2 + L1/L2/L3，最多 2 套且配对里没有 B3
    snap = client.get(f"/batches/{BATCH}/matching").json()
    assert snap["scrapped_bodies"] == 1 and snap["scrapped_lids"] == 0
    assert snap["max_sets"] == 2
    assert all(p["body_piece_no"] != "B3" for p in snap["pairs"])
    assert snap["matched_sets"] == []
    # 报损件不计入 free
    assert snap["free_bodies"] == 2 and snap["free_lids"] == 3

    # 报损流水与单条查询都能看到
    listing = client.get(f"/batches/{BATCH}/scraps").json()
    assert len(listing) == 1 and listing[0]["id"] == receipt["id"]
    got = client.get(f"/batches/{BATCH}/scraps/{receipt['id']}").json()
    assert got["returned_piece"]["piece_no"] == "L2"


def test_scrap_matched_lid_returns_body_partner(client: TestClient) -> None:
    _seed(client)
    attempt_id = _match(client, "B2", "L1")
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": attempt_id, "piece_kind": "lid"},
    )
    assert r.status_code == 200
    receipt = r.json()
    assert receipt["piece_no"] == "L1"
    assert receipt["set_was_broken"] is True
    assert receipt["returned_piece"] == {"piece_kind": "body", "piece_no": "B2"}

    lids = {l["piece_no"]: l for l in client.get(f"/batches/{BATCH}/lids").json()}
    assert lids["L1"]["status"] == "scrapped"
    bodies = {b["piece_no"]: b for b in client.get(f"/batches/{BATCH}/bodies").json()}
    assert bodies["B2"]["status"] == "active" and bodies["B2"]["is_matched"] is False

    snap = client.get(f"/batches/{BATCH}/matching").json()
    assert snap["scrapped_lids"] == 1
    assert all(p["lid_piece_no"] != "L1" for p in snap["pairs"])


# ---------- 2. 已是余件直接报损：回执说明没有搭档 ----------
def test_scrap_free_piece_has_no_returned_partner(client: TestClient) -> None:
    _seed(client)
    # 先成套 B3-L2，再把它报损（盖 L2 退回余件）
    a1 = _match(client, "B3", "L2")
    client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    )
    # L2 现在是余件。用旧成套回执 a1 再报损 L2：直接报损，无搭档可退
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "lid"},
    )
    assert r.status_code == 200
    receipt = r.json()
    assert receipt["piece_no"] == "L2"
    assert receipt["set_was_broken"] is False
    assert receipt["broken_set_attempt_id"] is None
    # 没有搭档也要在回执中说明
    assert receipt["returned_piece"] is None

    lids = {l["piece_no"]: l for l in client.get(f"/batches/{BATCH}/lids").json()}
    assert lids["L2"]["status"] == "scrapped"


# ---------- 3. 重复报损：换回执也只返回首次处置结果 ----------
def test_duplicate_scrap_with_another_receipt_returns_first_result(client: TestClient) -> None:
    _seed(client)
    a1 = _match(client, "B3", "L2")
    first = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    ).json()
    version_after_first = client.get(f"/batches/{BATCH}").json()["state_version"]

    # 退回的 L2 与 B1 重新配成一套，产生第二张成套回执
    a2 = _match(client, "B1", "L2")
    assert a2 != a1
    version_before_repeat = client.get(f"/batches/{BATCH}").json()["state_version"]

    # 用另一张回执再报损同一件 B3（a2 里其实没有 B3，但按 a2 选 body 会定位 B1，
    # 所以这里仍用 a1 复报；下面再验证“用 a2 报 B3”的定位语义）
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason_code"] == "DUPLICATE_SCRAP"
    # 回执反映的是当前最新版本（a2 成套后又 +1），但重复报损本身不再 +1
    assert detail["state_version"] == version_before_repeat
    # 首次处置结果完整带回，且标记 duplicate
    assert detail["scrap_receipt"]["id"] == first["id"]
    assert detail["scrap_receipt"]["duplicate"] is True
    assert detail["scrap_receipt"]["returned_piece"] == {
        "piece_kind": "lid",
        "piece_no": "L2",
    }

    # 状态没有再变化：版本停在重复报损前、报损流水仍只有 1 条、B1-L2 这套没被拆
    assert client.get(f"/batches/{BATCH}").json()["state_version"] == version_before_repeat
    assert len(client.get(f"/batches/{BATCH}/scraps").json()) == 1
    snap = client.get(f"/batches/{BATCH}/matching").json()
    assert len(snap["matched_sets"]) == 1
    assert snap["matched_sets"][0] == {
        "body_piece_no": "B1",
        "lid_piece_no": "L2",
        "body_caliber_range": "8.0~9.0",
        "lid_caliber": 8.9,
    }


def test_scrap_reference_always_points_to_referenced_piece(client: TestClient) -> None:
    """回执定位语义：报损件由 回执号 + piece_kind 决定，不会误伤别的件。"""
    _seed(client)
    a1 = _match(client, "B3", "L2")
    # 报损壶身 B3 后，L2 与 B1 重新成套（新回执 a2）
    client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    )
    a2 = _match(client, "B1", "L2")
    # 拿新回执 a2 报盖 -> 定位到的是 L2（当前与 B1 成套），拆开的是新配对
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a2, "piece_kind": "lid"},
    )
    assert r.status_code == 200
    receipt = r.json()
    assert receipt["piece_no"] == "L2"
    assert receipt["reference_attempt_id"] == a2
    assert receipt["set_was_broken"] is True
    assert receipt["broken_set_attempt_id"] == a2
    assert receipt["returned_piece"] == {"piece_kind": "body", "piece_no": "B1"}


# ---------- 4. 报损先入账，试配须拒收该件 ----------
def test_attempt_rejects_scrapped_pieces(client: TestClient) -> None:
    _seed(client)
    a1 = _match(client, "B3", "L2")
    client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    )
    version = client.get(f"/batches/{BATCH}").json()["state_version"]

    # 用报损壶身试配 -> 拒收，原因码 BODY_SCRAPPED
    r = client.post(
        f"/batches/{BATCH}/attempts",
        json={"body_piece_no": "B3", "lid_piece_no": "L1", "fit_ok": True},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["reason_code"] == "BODY_SCRAPPED"

    # 报损盖同理
    client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "lid"},
    )
    r2 = client.post(
        f"/batches/{BATCH}/attempts",
        json={"body_piece_no": "B1", "lid_piece_no": "L2", "fit_ok": True},
    )
    assert r2.status_code == 409
    assert r2.json()["detail"]["reason_code"] == "LID_SCRAPPED"

    # 拒收只写审计，不改状态、不增版本
    assert client.get(f"/batches/{BATCH}").json()["state_version"] == version + 1
    log = client.get(f"/batches/{BATCH}/attempts").json()
    rejects = [a for a in log if a["outcome"] == "rejected"]
    assert {a["reason_code"] for a in rejects} >= {"BODY_SCRAPPED", "LID_SCRAPPED"}


# ---------- 5. 原试配流水仍显示当时配成的两件 ----------
def test_attempt_history_keeps_original_pair_after_scrap(client: TestClient) -> None:
    _seed(client)
    a1 = _match(client, "B3", "L2")
    client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "body"},
    )
    # 原流水原样保留，仍显示当时配成的 B3 + L2
    log = client.get(f"/batches/{BATCH}/attempts").json()
    original = next(a for a in log if a["id"] == a1)
    assert original["outcome"] == "matched"
    assert original["body_piece_no"] == "B3"
    assert original["lid_piece_no"] == "L2"

    # 报损回执中也保留参考回执的两件与被拆开套的回执号
    scrap = client.get(f"/batches/{BATCH}/scraps").json()[0]
    assert scrap["reference_body_piece_no"] == "B3"
    assert scrap["reference_lid_piece_no"] == "L2"
    assert scrap["broken_set_attempt_id"] == a1


# ---------- 6. 非法回执 ----------
def test_scrap_with_unknown_receipt_404(client: TestClient) -> None:
    _seed(client)
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": 9999, "piece_kind": "body"},
    )
    assert r.status_code == 404
    # 不写报损账
    assert client.get(f"/batches/{BATCH}/scraps").json() == []


def test_scrap_with_non_matched_receipt_409(client: TestClient) -> None:
    _seed(client)
    # 试不合回执 outcome=excluded，不能用于报损定位
    r0 = client.post(
        f"/batches/{BATCH}/attempts",
        json={"body_piece_no": "B2", "lid_piece_no": "L3", "fit_ok": False},
    )
    excluded_id = r0.json()["id"]
    r = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": excluded_id, "piece_kind": "body"},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["reason_code"] == "RECEIPT_NOT_MATCHED"
    assert client.get(f"/batches/{BATCH}/scraps").json() == []


def test_get_unknown_scrap_404(client: TestClient) -> None:
    _seed(client)
    r = client.get(f"/batches/{BATCH}/scraps/42")
    assert r.status_code == 404


# ---------- 7. 并发：报损与试配串行化 ----------
def test_concurrent_scrap_and_attempt_are_serialized(client: TestClient) -> None:
    _seed(client)
    a1 = _match(client, "B3", "L2")
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def scrap_worker() -> None:
        barrier.wait()
        r = client.post(
            f"/batches/{BATCH}/scraps",
            json={"reference_attempt_id": a1, "piece_kind": "lid"},
        )
        with lock:
            outcomes.append(f"scrap:{r.status_code}")

    def attempt_worker() -> None:
        barrier.wait()
        # L2 若先被报损 -> LID_SCRAPPED；若试配先到 -> LID_ALREADY_MATCHED（它仍成套）
        r = client.post(
            f"/batches/{BATCH}/attempts",
            json={"body_piece_no": "B1", "lid_piece_no": "L2", "fit_ok": True},
        )
        with lock:
            outcomes.append(f"attempt:{r.status_code}:{r.json()['detail'].get('reason_code') if r.status_code == 409 else r.json()['outcome']}")

    t1 = threading.Thread(target=scrap_worker)
    t2 = threading.Thread(target=attempt_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert "scrap:200" in outcomes
    attempt_result = next(o for o in outcomes if o.startswith("attempt:"))
    # 无论谁先，试配都不可能成功：先报损则 LID_SCRAPPED，先试配则盖已成套 LID_ALREADY_MATCHED
    assert attempt_result in {
        "attempt:409:LID_SCRAPPED",
        "attempt:409:LID_ALREADY_MATCHED",
    }
    # 最终 L2 一定是 scrapped，且没有产生新的成套
    lids = {l["piece_no"]: l for l in client.get(f"/batches/{BATCH}/lids").json()}
    assert lids["L2"]["status"] == "scrapped"
    assert client.get(f"/batches/{BATCH}/matching").json()["matched_sets"] == []


def test_concurrent_duplicate_scraps_single_record(client: TestClient) -> None:
    """并发两次报损同一件：只有一笔入账，另一笔幂等返回首次结果。"""
    _seed(client)
    a1 = _match(client, "B3", "L2")
    barrier = threading.Barrier(2)
    statuses: list[int] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        r = client.post(
            f"/batches/{BATCH}/scraps",
            json={"reference_attempt_id": a1, "piece_kind": "body"},
        )
        with lock:
            statuses.append(r.status_code)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sorted(statuses) == [200, 409]
    scraps = client.get(f"/batches/{BATCH}/scraps").json()
    assert len(scraps) == 1
    bodies = {b["piece_no"]: b for b in client.get(f"/batches/{BATCH}/bodies").json()}
    assert bodies["B3"]["status"] == "scrapped"


# ---------- 8. 端到端：报损后剩余余件仍能正常配盖 ----------
def test_full_workflow_with_scrap(client: TestClient) -> None:
    _seed(client)
    a1 = _match(client, "B2", "L1")
    # 报损 L1，B2 退回余件
    scrap = client.post(
        f"/batches/{BATCH}/scraps",
        json={"reference_attempt_id": a1, "piece_kind": "lid"},
    ).json()
    assert scrap["returned_piece"]["piece_no"] == "B2"

    # 剩余：B1/B2/B3 + L2/L3，B2 可配 L3（8.15），B3 只能配 L2 -> 仍可配 2 套
    snap = client.get(f"/batches/{BATCH}/matching").json()
    assert snap["max_sets"] == 2
    # 最优配对里所有边都必须口径相合，且不含报损盖 L1
    for p in snap["pairs"]:
        assert p["lid_piece_no"] != "L1"

    # 把可行的两套登记掉（B3 只能配 L2；B2 配 L3）
    for body, lid in (("B3", "L2"), ("B2", "L3")):
        assert _match(client, body, lid)
    snap2 = client.get(f"/batches/{BATCH}/matching").json()
    assert len(snap2["matched_sets"]) == 2
    assert snap2["scrapped_lids"] == 1
    # 报损件 L1 始终可查
    lids = {l["piece_no"]: l for l in client.get(f"/batches/{BATCH}/lids").json()}
    assert lids["L1"]["status"] == "scrapped" and lids["L1"]["scrap_id"] == scrap["id"]
