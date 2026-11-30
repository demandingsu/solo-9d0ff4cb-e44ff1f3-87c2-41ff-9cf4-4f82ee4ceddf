#!/usr/bin/env bash
# 陶壶配盖 API 端到端演示：从建批、录入、配盖查询到试合/试不合登记。
# 用法：BASE_URL=http://127.0.0.1:8000 bash scripts/demo.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
BATCH="demo-$(date +%H%M%S)"
j() { python3 -m json.tool; }

echo "== 1. 新建批次 $BATCH =="
curl -sS -X POST "$BASE_URL/batches" \
  -H 'Content-Type: application/json' \
  -d "{\"batch_no\":\"$BATCH\",\"note\":\"师傅演示批\"}" | j

echo "== 2. 录入 3 个壶身（可接受盖口径范围） =="
for body in 'B1 8.0 9.0' 'B2 8.0 8.2' 'B3 8.8 9.2'; do
  set -- $body
  curl -sS -X POST "$BASE_URL/batches/$BATCH/bodies" -H 'Content-Type: application/json' \
    -d "{\"piece_no\":\"$1\",\"min_caliber\":$2,\"max_caliber\":$3}" | j
done

echo "== 3. 录入 3 个盖（实测口径） =="
for lid in 'L1 8.1' 'L2 8.9' 'L3 8.15'; do
  set -- $lid
  curl -sS -X POST "$BASE_URL/batches/$BATCH/lids" -H 'Content-Type: application/json' \
    -d "{\"piece_no\":\"$1\",\"caliber\":$2}" | j
done

echo "== 4. 查询余件最多套数与配对（最大二分匹配，期望 3 套） =="
curl -sS "$BASE_URL/batches/$BATCH/matching" | j

echo "== 5. 试不合：B2-L3 排除，两件仍可各自另配 =="
curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B2","lid_piece_no":"L3","fit_ok":false}' | j

echo "== 6. 试合但会降低最大套数：B1-L1 应被 409 拒绝（B2 将无盖可配） =="
curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B1","lid_piece_no":"L1","fit_ok":true}' | j || true

echo "== 7. 试合合法配对：B2-L1 登记成套（记下成套回执号） =="
MATCH_RECEIPT=$(curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B2","lid_piece_no":"L1","fit_ok":true}')
echo "$MATCH_RECEIPT" | j
MATCH_ID=$(echo "$MATCH_RECEIPT" | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

echo "== 8. 口径不合的回报被拒绝：B3-L1（且 L1 已成套） =="
curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B3","lid_piece_no":"L1","fit_ok":true}' | j || true

echo "== 9. 旧单回报（expected_version=1）：按最新状态判定并标记 version_stale =="
curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B3","lid_piece_no":"L2","fit_ok":true,"expected_version":1}' | j

echo "== 10. 最终配盖状态与回报流水 =="
curl -sS "$BASE_URL/batches/$BATCH/matching" | j
curl -sS "$BASE_URL/batches/$BATCH/attempts" | j

echo "== 11. 成套件报损：按回执 $MATCH_ID（B2-L1 成套）报损盖 L1，壶身 B2 退回余件 =="
SCRAP=$(curl -sS -X POST "$BASE_URL/batches/$BATCH/scraps" -H 'Content-Type: application/json' \
  -d "{\"reference_attempt_id\":$MATCH_ID,\"piece_kind\":\"lid\"}")
echo "$SCRAP" | j

echo "== 12. 重复报损（同一回执再报一次）：409 且只返回首次处置结果，状态不变 =="
curl -sS -X POST "$BASE_URL/batches/$BATCH/scraps" -H 'Content-Type: application/json' \
  -d "{\"reference_attempt_id\":$MATCH_ID,\"piece_kind\":\"lid\"}" | j || true

echo "== 13. 报损后状态：L1 标注 scrapped、配盖建议跳过、试配 L1 被拒收 =="
curl -sS "$BASE_URL/batches/$BATCH/lids" | j
curl -sS "$BASE_URL/batches/$BATCH/matching" | j
curl -sS -X POST "$BASE_URL/batches/$BATCH/attempts" -H 'Content-Type: application/json' \
  -d '{"body_piece_no":"B2","lid_piece_no":"L1","fit_ok":true}' | j || true
curl -sS "$BASE_URL/batches/$BATCH/scraps" | j

echo "演示批次号: $BATCH"
