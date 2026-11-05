# WP1 — ผลก่อน/หลังแก้ (staging, ยังไม่ทับ `data/generated/`)

อัปเดต 1 พ.ย. 2026 · เครื่องมือ: `scripts/generate_data.py` (anchor 2026-10-16 เท่ากับชุดเดิม) · ก่อนแก้: `reports/before_fix/` · หลังแก้: `reports/after_fix_staging/`

## ที่แก้ในโค้ด
1. harsh (DEM) เป็น **วินาที**: ตัด ×5, `occurrences` = 1 ต่อหน้าต่าง, `duration_s` = วินาทีใน state (D-14)
2. **Headway / Overtaking / Speeding ระดับ 1** = น้ำหนัก 0 และไม่สร้าง event ตาม i-DREAMS (D-22, D-23); Fatigue ระดับ 1 และ Harsh ไม่เปลี่ยน (D-24)
3. ตัดนาทีที่ `GPS_distances_sum` > 3,000 ม. ออกจาก `distance_km` (P8)
4. `RISK_SCALE` 60,000 → **14,600** (ให้ trip มัธยฐาน ≈ 50)

## ผลที่วัดได้ (652 trips)
| รายการ | ก่อน | หลัง |
|---|---|---|
| จำนวน event | 119,397 | 94,066 (−25,331 ระดับ 1) |
| ระดับ 1 ของ headway/overtaking/speeding ที่เหลือเป็น event | มี | 0 |
| overtaking event | 2,365 | **0** (ใน sample มีแต่ระดับ 1) |
| trip HIGH / MEDIUM / LOW | 139 / 335 / 178 | 187 / 258 / 207 |
| risk_score มัธยฐาน (เฉลี่ย) | 49.1 (51.9) | 49.9 (54.9) |
| Spearman อันดับ risk_score รายทริป ก่อน–หลัง | | 0.867 |
| ระยะทางรวม | 41,537 กม. | 38,657 กม. (43 trips เปลี่ยน) |
| harsh `occurrences` สูงสุด / `duration_s` สูงสุด | (นับวินาทีเป็นครั้ง) | 1 / 60 |

สัดส่วน penalty (%): headway 2.9→5.9 · overtaking 0.1→0.0 · speeding 9.7→20.8 · fatigue 7.2→22.7 · harsh_accel 13.9→8.8 · harsh_brake 13.7→8.7 · harsh_corner 52.4→33.2

อันดับคนขับ (1 = เสี่ยงสุด): D005 3→1, D001 2→2, D003 1→3, D007 9→4, D006 7→5, D010 8→6, D004 4→7, D008 6→8, D009 5→9, D002 10→10 (3 อันดับบนเป็นชุดเดิม)

## ข้อสังเกต
- harsh_corner ยังเป็น 33% ของ penalty เพราะ Harsh คงน้ำหนักเดิม (D-24, R-10 ยังเปิด)
- HIGH เพิ่มจาก 21% เป็น 29% ของ trip หลังปรับสเกลให้มัธยฐาน 50 (เกณฑ์ ≥ 65 ไม่เปลี่ยน) เพราะรูปร่างการกระจายคะแนนเปลี่ยน
- overtaking ไม่มี event เลย: UC/คำถามเรื่อง "แซง" จะได้ผลว่างเปล่า (FB-04) ควรตัดสินใจว่าจะซ่อนหมวดนี้จากบอทหรือไม่

## วิธีนำไปใช้ (ต้องรันที่เครื่องคุณ)
```
cd work-space/chatbot-with-idream
cp reports/after_fix_staging/*.csv reports/after_fix_staging/risk_config.json data/generated/
python scripts/seed_mongo.py
python tests/smoke_test.py
```
(ใช้ `cp` แทนการรัน `generate_data.py` ใหม่ เพื่อให้วันที่ตรงกับชุดเดิม ถ้ารันใหม่ วันที่จะ anchor เป็นวันนี้)
