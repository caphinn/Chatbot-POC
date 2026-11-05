# เอกสารออกแบบ POC — Chatbot คนขับ บนข้อมูล i-Dreams (ตัวอย่าง)

> โฟลเดอร์: `work-space/chatbot-with-idream` · Use case ต้นทาง: `work-space/AI-chatbot-Langgraph/ChatBot use-case.md` · ข้อมูลต้นทาง: `data-sample/i-Dreams/`
> ปรับปรุงล่าสุด: 5 พ.ย. 2026 (หลังแก้ WP1–WP4)
> สถานะ: **POC** — LLM เป็น mock, UI เป็นแบบกดเลือกคำถาม (ไม่มีช่องพิมพ์), แต่ใช้ **2 Databases จริง (PostgreSQL สำหรับ Chat Session/Checkpoints + MongoDB สำหรับ Fleet Data) + LangGraph จริง + Governed API จริง**

---

## 1. เป้าหมายและขอบเขต

พิสูจน์สถาปัตยกรรมตามแผนภาพ (Dashboard → LangGraph *Tool Calling* → **Governed API Tool Service** → MongoDB Fleet Query → LangGraph *Synthesis* → UI) แบบ end-to-end โดยแยกสัดส่วนการจัดเก็บข้อมูลออกเป็น 2 ฐานข้อมูลอย่างชัดเจน:
1. **PostgreSQL**: จัดเก็บ Session & Checkpoint ของ Chatbot (`thread_id`, conversation state, chat history) ผ่าน `PostgresSaver` ของ LangGraph
2. **MongoDB**: จัดเก็บข้อมูลพฤติกรรมการขับขี่และกองรถ (`driver_trip_histories`, `driver_events`, `alert_codes`)

| ทำใน POC นี้ | ยังไม่ทำ |
|---|---|
| 5 use case ข้อมูล (UC-01…UC-05) ผ่าน MongoDB Aggregations | Dashboard Guide (เดิม REQ-01), Calculation Tool (REQ-05), Generate Chart (REQ-06), Safety Report (REQ-08) |
| 6 fallback (FB-01…FB-06) + glossary | Reward/Tier (REQ-11) — ไม่มีในข้อมูล |
| Governed API: RBAC, input guard, Pydantic, temporal normalizer, safety limit | ระบบ login จริง (role เป็น dropdown) |
| 2 Databases Setup (Postgres 16 + MongoDB 7.0 via Docker Compose) | Single-sign-on (SSO) |
| Mock LLM (rule-based ซ่อนหลัง interface) | LLM จริง / API key |
| หน้าเว็บหน้าเดียว **ไม่มีช่องพิมพ์** — กดปุ่มเลือกคำถาม | ช่องพิมพ์อิสระ, Next.js (ตกลงแล้วว่าไม่ต้องทำ ใช้ปุ่มต่อไป) |

### 1.1 ข้อมูลสังเคราะห์/ที่ทีมสร้างเอง (ต้องบอกชัดตอน demo และในรายงาน)

i-DREAMS เป็น **mock data เพื่อแสดงระบบ** (ยังไม่ได้ทดสอบกับระบบรุ่นพี่/G7 จริง) สิ่งต่อไปนี้ **ไม่ได้มาจาก i-DREAMS**:

| รายการ | ที่มา |
|---|---|
| ทะเบียนรถ / ชื่อคนขับ | `mapping_vehicles.csv`, `mapping_drivers.csv` (ข้อมูลดิบมีแค่ UUID) |
| วันที่ | re-base เวลาให้ถามเช่น "52 วันล่าสุด" ได้ (หัวข้อ 6); `source_trip_start` เก็บเวลาเดิมไว้ |
| `risk_score` 0–100 และ `risk_level` | สูตรที่ทีมกำหนดเอง ชั่วคราว (หัวข้อ 8) |
| Alert code (`A0101`–`A0703`) | ตั้งเอง ไม่ใช่ code ของระบบจริง (หัวข้อ 7) |
| Episode ของ event | รวมหน้าต่างที่ห่าง ≤ 90 วินาทีเป็น 1 ครั้ง (หัวข้อ 4.4) |
| "ความเหนื่อยล้า" (Fatigue) | ประเมินจากเวลา/ระยะที่ขับ ไม่ได้ตรวจจากอาการ (หัวข้อ 4.2) |

บอทและ UI แจ้งเรื่องนี้ให้ผู้ใช้แล้ว (แถบเตือนบนหน้าเว็บ + glossary GL-02)

---

## 2. การ Reindex — index เดิม → index ใหม่

เอกสารเดิมใช้ `REQ-xx` สำหรับ use case และ `Case A–F` สำหรับ fallback เนื่องจาก POC ทำแค่บางส่วน จึงรันเลขใหม่ให้ต่อเนื่อง **UI แสดงทั้ง id ใหม่และ id เดิมในทุกคำตอบ** (เช่น `UC-02 · Warning History · เดิม REQ-03`)

### 2.1 Use case

| id ใหม่   | ชื่อ                         | **id เดิม** | Tier | Tool (Governed API) | แหล่งข้อมูล (MongoDB)   | UI component                     | ความหมายของ id                                                                          |
| --------- | ---------------------------- | ----------- | ---- | ------------------- | ----------------------- | -------------------------------- | --------------------------------------------------------------------------------------- |
| **UC-01** | Driver Risk Score            | REQ-02      | 1    | `risk_score`        | `driver_trip_histories` | Stat tile + แท่งรายวัน           | คะแนนเสี่ยงของทะเบียน/คนขับหนึ่งราย ในช่วงเวลาที่ระบุ เทียบกับช่วงก่อนหน้าที่ยาวเท่ากัน |
| **UC-02** | Warning History              | REQ-03      | 1    | `warning_history`   | `driver_events`         | Alert card (แดง/เหลือง)          | รายการ **คำเตือน = event ระดับ ≥ 2** (MEDIUM/HIGH) เรียงใหม่สุดก่อน                     |
| **UC-03** | AI Event Log (แนว G7)        | REQ-04      | 1    | `event_log`         | `driver_events`         | ตัวเลขรวม + แยกประเภท + timeline | **นับ** และแยกประเภท event **ทุกระดับ** (≥ 1) กรองตามประเภทได้ เช่น "ขับเร็วกี่ครั้ง"   |
| **UC-04** | Driver Ranking / Leaderboard | REQ-09      | 1    | `driver_ranking`    | `driver_trip_histories` | ตารางจัดอันดับ + แท่ง            | Top-N คนขับเสี่ยงสูงสุดในช่วงเวลา (ค่าเริ่มต้น 5, สูงสุด 20)                            |
| **UC-05** | Trip Timeline Reconstruction | REQ-07      | 2    | `trip_timeline`     | ทั้งสอง collection      | Timeline card                    | ทุกทริปของทะเบียนหนึ่งใน **วันเดียว** พร้อม event เรียงตามเวลา                          |

ตัดออกจาก POC (ยังอยู่ในเอกสารเดิม): REQ-01, 05, 06, 08, 10–14

**UC-02 กับ UC-03 ต่างกันอย่างไร:** เดิมเป็น 2 collection (`warning_history`, `ai_event_log`) แต่เรามี event stream เดียว จึงแยกด้วย **ระดับความรุนแรง** — UC-02 คือสิ่งที่เตือนคนขับจริง (level ≥ 2) ส่วน UC-03 คือทุกอย่างที่ AI ตรวจจับได้

### 2.2 Fallback

| id ใหม่   | ชื่อ                          | **id เดิม** | กลยุทธ์ซ่อม (จากเอกสารเดิม)                          | เงื่อนไขที่เกิดใน POC                                                                                                                        |
| --------- | ----------------------------- | ----------- | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| **FB-01** | นอกขอบเขต (Out-of-domain)     | Case A      | Options (≤ 3 + "อื่น ๆ")                             | Mock LLM ไม่พบ tool/คำใน domain (เช่น "วันนี้อากาศเป็นไง")                                                                                   |
| **FB-02** | กำกวม (Ambiguous multi-match) | Case B      | Options                                              | มีคำใน domain แต่ไม่ชัดว่าต้องการอะไร (เช่น "ดูข้อมูลคนขับทะเบียน X")                                                                        |
| **FB-03** | ขาด parameter                 | Case C      | Keyword confirmation + out-of-vocabulary explanation | Governed API แจ้งว่าขาด `identity` และ/หรือ `relative_time` → บอกที่ขาด **ทั้งหมดในข้อความเดียว**                                            |
| **FB-04** | ไม่พบข้อมูล                   | Case D      | Actionable resource                                  | เรียก tool สำเร็จแต่ได้ 0 แถว → บอกเหตุผล + ปุ่ม "ขยายเป็น 52 วันล่าสุด" (เหตุผลต่างกันระหว่าง *ไม่รู้จักทะเบียน* กับ *ไม่มีทริปในช่วงนั้น*) |
| **FB-05** | ล้มเหลวซ้ำ → Defer            | Case F      | Defer                                                | fallback ติดกันถึง `FALLBACK_DEFER_THRESHOLD = 2` ครั้ง → ลิงก์ไป Dashboard + ติดต่อทีม Data แล้วรีเซ็ตตัวนับ                                |
| **FB-06** | ไม่มีข้อมูลประเภทนี้ในชุดข้อมูล | (ใหม่ · D-15) | บอกว่าไม่มี + ตอบแบบใกล้เคียง (หาว/หลับตา → ความเหนื่อยล้า ซึ่งประเมินจากเวลาขับ) | ถามมือถือ/บุหรี่/ละสายตา/เตือนชนด้านหน้า/หัวใจ/แซง → ไม่เรียก Governed API และ **ไม่นับในตัวนับ FB-05** |

(เอกสารเดิมไม่มี "Case E" id ใหม่จึงเป็น 01–05 ต่อเนื่อง)

### 2.2.1 Glossary (ตอบจากความรู้ในบอท ไม่เรียก Governed API และไม่นับใน `fail_count`)

| id | คำถามตัวอย่าง | เนื้อหา |
|---|---|---|
| **GL-01** | risk score คืออะไร | สูตรและความหมายของคะแนน (หัวข้อ 8) |
| **GL-02** | ข้อมูลนี้คืออะไร มาจากไหน | แหล่งข้อมูล i-DREAMS และส่วนที่เป็นข้อมูลสังเคราะห์ (หัวข้อ 1.1) |
| **GL-03** | ระดับเตือน (level) หมายถึงอะไร | level 1–3 ของแต่ละประเภท |
| **GL-04** | ตอบเรื่องอะไรได้บ้าง | รายการ use case ที่บอทรองรับ |

โค้ดอยู่ที่ `app/knowledge.py`, ปุ่มตัวอย่างอยู่ใน `app/scenarios.py`

### 2.3 id ใหม่เพิ่มเติม: Guardrail (ไม่มีใน index เดิม — มาจากแผนภาพสถาปัตยกรรม)

| id        | ชื่อ                            | เงื่อนไข                                                                                     | แสดงผล                                                                  |
| --------- | ------------------------------- | -------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| **GR-01** | Input guard / Validation reject | พบ pattern SQL/prompt injection, รูปแบบทะเบียนผิด, อ่านช่วงเวลาไม่ออก, มี field ที่ไม่รองรับ | ข้อความภาษาไทยที่เข้าใจง่าย (ไม่โชว์ error ดิบ) และนับรวมในตัวนับ FB-05 |
| **GR-02** | RBAC reject                     | role `viewer` เรียก `driver_ranking` / `trip_timeline`                                       | "บทบาท 'viewer' ไม่มีสิทธิ์…"                                           |

---

## 3. สถาปัตยกรรม 2 ฐานข้อมูล (2-DB Architecture)

```
 UI (หน้าเดียว กดเลือกคำถาม)
   │  POST /api/chat {thread_id, text, role}
   ▼
 LangGraph (app/graph.py)
   │  Checkpointer: PostgresSaver (app/chat_db.py) ──► PostgreSQL (idream_chat: 5433)
   │                                                   [checkpoints, blobs, writes]
   ▼
 extract_intent ──► LLM black box (MockLLM) → {"tool_name","parameters"}
        │ ไม่มี tool / กำกวม ─────────────────────────────► fallback_gate
        ▼
   resolve_context  ("อันดับ 1" → คนขับจาก leaderboard ก่อนหน้า)
        ▼
   call_tool ─────► Governed API Tool Service (app/governed_api.py)
        │              1 RBAC → 2 input guard → 3 Pydantic → 4 required params
        │              → 5 temporal normalizer → 6 safety limit (≤20)
        │              → 7 MongoDB read-only queries / aggregation pipelines
        │                                                           │
        │ ขาด param / ไม่ผ่าน / ไม่มีสิทธิ์ / ไม่พบข้อมูล ──► fallback_gate   ▼
        ▼ ok                                                    MongoDB (idream_fleet: 27018)
   synthesize ──► LLM black box → ข้อความไทยสั้น ๆ + UI component
   fallback_gate ─► fb_defer | fb_out_of_domain | fb_ambiguous | fb_missing | fb_no_data | fb_rejected
   extract_intent ─► glossary (อธิบายข้อมูล/risk score/level · ไม่เข้า Governed API) | fb_no_such_data (FB-06 · ไม่นับใน fail_count)
```

* **PostgreSQL (Session & History Store)**: เก็บ checkpoint state ในระดับ thread ID ผ่านตาราง `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` จัดการตัวแปร `fail_count` (สำหรับ FB-05) และ `last_ranking` + `last_time` เพื่อให้ถามต่อว่า "อันดับ 1 มีปัญหาอะไรบ้าง" หลัง UC-04 ได้
* **MongoDB (Fleet Operational Store)**: เก็บข้อมูลรถ ทริป และเหตุการณ์ย่อยใน Collections: `driver_trip_histories`, `driver_events`, และ `alert_codes` รองรับ aggregation การวิเคราะห์พฤติกรรมคนขับ
* **LLM black box**: `app/llm.py` กำหนด interface `LLMClient` (`extract_intent`, `synthesize`) โดย `MockLLM` ใช้ keyword/regex ถ้าจะใช้โมเดลจริง ให้เขียน 2 method นี้แล้วคืนค่าจาก `get_llm()` ส่วนอื่นไม่ต้องแก้
* **Trace panel**: ทุกคำตอบมีส่วนพับได้ แสดง node ของ LangGraph, JSON ของ tool call, ขั้นตอนใน Governed API และ parameter ที่ normalize แล้ว

---

## 4. ข้อมูล

### 4.1 ต้นทาง (i-Dreams sample)

* `i-Dream-Sample_dataset.csv` — **52,770 แถว × 85 คอลัมน์** 1 แถว = **หน้าต่าง 60 วินาที** ของทริป
* 652 ทริป · 10 คนขับ · 8 คัน (ทั้งหมดเป็น `Truck`) · **52 วันที่มีข้อมูล** อยู่ในช่วง 2021-09-20 ถึง 2022-05-17 คนขับแต่ละคนใช้รถคันเดียว ส่วนรถ 2 คันมีคนขับ 2 คน
* มีแต่ UUID นิรนาม **ไม่มี** ทะเบียน, ชื่อคนขับ, พิกัด lat/lon, alert code หรือ driver profile → จึงไม่มีตาราง `driver_profiles` ข้อมูลตัวตนถูกใส่ไว้ในสอง collection ข้างล่างเลย (ตามที่คุยกัน: เหมือนมี DB driver-trip เดียว)
* คอลัมน์หลัก: iDreams maps `Headway / Overtaking / Speeding / Fatigue` (Fatigue วัดจากเวลา/ระยะที่ขับ ไม่ใช่อาการง่วง) × `level_0..3` (`*_sum` = **จำนวนวินาที** ที่อยู่ใน level นั้นในหน้าต่าง; level 0 ปกติ, 1 เตือน, 2 อันตราย, 3 เสี่ยงอุบัติเหตุที่หลีกเลี่ยงได้) · harsh events `DEM_evt_{ha,hb,hc}_lvl_{L,M,H}_sum` (= **จำนวนครั้ง**) · `ME_Car_speed_mean`, `GPS_distances_sum` ฯลฯ

### 4.2 ข้อสังเกตคุณภาพข้อมูลที่พบระหว่างทำ

| สิ่งที่พบ                                                                                                             | วิธีจัดการ                                            |
| --------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| `Drowsiness`, `Distraction_Map_mean` มีใน *Data Description.docx* แต่ **ไม่มีใน CSV**                                 | ไม่ใช้ ใช้ `iDreams_Fatigue_Map` เป็น "ความเหนื่อยล้า (Fatigue)" ซึ่งวัดจากเวลา/ระยะที่ขับ (อาจารย์ยืนยัน: fatigue = fatigue) ไม่ได้ตรวจจากอาการ ต้องบอกผู้ใช้ทุกครั้งที่แสดง |
| ชื่อคอลัมน์ harsh event สลับกัน (`DEM_evt_hc_lvl_H_mean` อยู่ในบล็อกเบรก, `DEM_evt_hb_lvl_H_mean` อยู่ในบล็อกโค้ง)    | ใช้เฉพาะคอลัมน์ `*_sum` ซึ่งชื่อสอดคล้องกัน           |
| `GPS_distances_sum` / `GPS_spd_mean` ว่างราว 15% — `distance_km` รวมเฉพาะหน้าต่างที่มีค่า (เป็น NULL ถ้าว่างทั้งทริป) | ระยะทางเป็นค่าต่ำสุด (lower bound) และตัดนาทีที่ `GPS_distances_sum` > 3,000 ม. ออก (ค่าผิดปกติ) |
| Headway มี `level_-1` เพิ่ม (ไม่มีรถคันหน้า)                                                                          | ไม่นับเป็นความเสี่ยง                                  |
| มีคอลัมน์คั่น `check`/`Check` 2 คอลัมน์                                                                               | ตัดทิ้ง                                               |
| ข้อมูลหนาแน่นมาก (ราว 35% ของวินาทีอยู่ใน speeding level ≥ 1)                                                         | ปรับ scale ของ risk score ให้เข้ากับข้อมูล (หัวข้อ 8) |
| Overtaking ใน sample มีแต่ level 1 ซึ่งไม่นับเป็น event (D-22/D-23) | ผล: ไม่มี overtaking event เลย บอทจึงตอบคำถามเรื่อง "แซง" ด้วย FB-06 พร้อมอธิบายว่า sample ไม่มีเหตุการณ์ระดับอันตราย (`app/knowledge.py`) ไม่ได้ส่งไป query จนได้ผลว่าง |

### 4.3 ไฟล์ที่สร้าง (`data/generated/` โดย `scripts/generate_data.py`)

| ไฟล์                                          | จำนวนแถว | เนื้อหา                                                                                                                         |
| --------------------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `i-Dream-Sample_dataset.shifted.csv`          | 52,770   | โครงสร้าง/คอลัมน์เหมือน sample ทุกอย่าง **เปลี่ยนเฉพาะ** `trip_start_`, `tirp_start_time`, `trip_end_` เป็นเวลาที่ re-base แล้ว |
| `mapping_vehicles.csv`, `mapping_drivers.csv` | 8 / 10   | ตาราง map ID → ตัวตนปลอม (หัวข้อ 5)                                                                                             |
| `driver_trip_histories.csv`                   | 652      | 1 แถวต่อ 1 ทริป                                                                                                                 |
| `driver_events.csv`                           | 94,066   | 1 แถวต่อ (หน้าต่าง 60 วินาที × ประเภท event) ที่เป็น event — level ≥ 1 ยกเว้น level 1 ของ Headway/Overtaking/Speeding ที่ถือว่าปกติ |
| `alert_codes.csv`                             | 21       | พจนานุกรม alert code ครบ 21 รหัส (รวม level 1 ของสามประเภทข้างบนที่ไม่เกิดเป็น event) (หัวข้อ 7) |
| `daily_timeseries_stats.csv`                  | –        | สถิติรายวัน (ดู `docs/DAILY_TIMESERIES_STATS.md`) |
| `risk_config.json`                            | –        | ค่าคงที่ที่ใช้คำนวณคะแนน (แอปอ่านไฟล์นี้ ทำให้ DB กับแอปใช้สูตรตรงกันเสมอ)                                                      |

### 4.4 Collections ใน MongoDB (`scripts/seed_mongo.py`, DB `idream_fleet`)

* **`driver_trip_histories`** — `trip_id` (unique), `driver_id`, `driver_name`, `vehicle_no`, `license_plate`, `vehicle_class`, `trip_start/end` (UTC), `source_trip_start` (เวลาเดิมใน sample), `duration_s`, `windows`, `distance_km`, `avg_speed_kmh`, วินาทีที่อยู่ในแต่ละ level ของ iDreams map (`speeding_l1_s` …), จำนวนวินาทีของ harsh ต่อประเภท/level (`harsh_brake_l2` …), `penalty_points`, `risk_score`, `risk_level` · index: `trip_id`, (`license_plate`,`trip_start`), (`driver_name`,`trip_start`), `trip_start`
* **`driver_events`** — `event_id`, `trip_id`, `driver_*`, `license_plate`, `occurred_at`, `alert_code`, `event_type`, `level`, `severity`, `occurrences`, `duration_s`, `speed_kmh` · index: `trip_id`, (`license_plate`,`occurred_at`), (`driver_name`,`occurred_at`), (`trip_id`,`event_type`,`occurred_at`)
* **`alert_codes`** — พจนานุกรม (ชื่อไทย/อังกฤษ, severity, `alert_no`) · unique index `alert_code`
* Postgres (`idream_chat`) เก็บเฉพาะ checkpoint ของ LangGraph (หัวข้อ 3) ส่วน `legacy/db/schema.sql` และ `legacy/scripts/load_db.py` เป็นของเดิมจากตอนที่ fleet data อยู่ใน Postgres ตอนนี้ **แอปไม่ได้ใช้** (ย้ายมาเก็บไว้อ้างอิง)
* เก็บเวลาเป็น UTC ทั้งหมด บอทแปลงเป็น **Asia/Bangkok (+07:00)** ตอนแสดงผลและตอนตีความ "เมื่อวาน" ฯลฯ

**"event" ในมุมผู้ใช้คืออะไร?** ตารางเก็บ 1 แถวต่อ 1 นาที ถ้านับตรง ๆ การขับเร็วต่อเนื่อง 10 นาทีจะกลายเป็น 10 "ครั้ง" Governed API จึงรวมหน้าต่างที่ติดกัน (ห่างกัน ≤ 90 วินาที) ของทริปเดียวกันและประเภทเดียวกันเป็น 1 **episode** (`build_episodes_from_events()` ใน `app/governed_api.py`, ค่า `EPISODE_GAP_SECONDS`) และใช้ **level สูงสุด** ของ episode ตัวเลขใน UC-02/03/05 จึงเป็นจำนวน episode ส่วน harsh นับ **วินาที** ใน penalty (D-14) แต่ "กี่ครั้ง" ที่ตอบผู้ใช้คือจำนวน episode

---

## 5. ตาราง map ตัวตน (ทะเบียน/ชื่อคนขับ ปลอม)

สร้างแบบ deterministic (seed `42`, เรียงตาม UUID) รันสคริปต์ซ้ำจะได้ผลเดิมทุกครั้ง ถ้าอยากได้ชุดใหม่ให้ใส่ `--seed N` รูปแบบทะเบียน: เลข 1 หลัก + พยัญชนะไทย 2 ตัว + `-` + เลข 4 หลัก (เหมือนตัวอย่าง `1กก-9999`)

| vehicle_uuid           | vehicle_no | license_plate |
| ---------------------- | ---------- | ------------- |
| 2BynoUAz6gUFXsZZVcZYVn | V001       | 2กฮ-5506      |
| 45ad4w4xcNXFGkCCbpmLoP | V002       | 4ญจ-2679      |
| V3hVyKn2s8Eg2gvXuWLg4v | V003       | 9คว-7912      |
| adTd5giTwWG5hdfTybhMTK | V004       | 1กค-4582      |
| hc5zmGkbkP6trjDqQAirjS | V005       | 4รศ-1434      |
| trjRuqrevcYzZDAEQUDabD | V006       | 9ชอ-9928      |
| xtgrgrzB35k5A2bHepvXJY | V007       | 7ญม-5557      |
| yhZ7ckUfsNBh5SyPYMVrmD | V008       | 1ฉอ-7924      |

| driver_uuid            | driver_id | driver_name        | จำนวนทริป |
| ---------------------- | --------- | ------------------ | --------- |
| DvXPonvQz5QNkACwGuTsPS | D001      | มานะ พงษ์ไพร       | 28        |
| Xkh5WhyaykN3aC7DzN5oh2 | D002      | ปรีชา บุญเรือง     | 19        |
| bNbPAVPo7gptFfExTySn6d | D003      | สมศักดิ์ มั่นคง    | 8         |
| gKuZ82uoZzdEgxsgZuE28h | D004      | กิตติพงษ์ แก้วมณี  | 110       |
| hmA9L8dfQWoVu2xWRDQJbo | D005      | ชัยวัฒน์ เพชรรัตน์ | 100       |
| iEKbMYCcAd3GxZKQK2wSC6 | D006      | ธนากร จันทร์เพ็ญ   | 76        |
| jT6H2btcwJvhuAZqxrpZft | D007      | สมชาย ทองคำ        | 90        |
| qJVMUKKVjPsoiyLULDKENP | D008      | ณรงค์ สุขสวัสดิ์   | 188       |
| wTJesJNuzFCjqXcJLhp8dT | D009      | วิชัย ศรีสุข       | 8         |
| yWEzHhM5Bzg2Qg4fwYTxzp | D010      | ประเสริฐ ใจดี      | 25        |

> ชื่อและทะเบียนทั้งหมดเป็นข้อมูลสมมติ ไฟล์เต็มอยู่ที่ `data/generated/mapping_*.csv`

---

## 6. การ re-base เวลา (ให้มีข้อมูลถึง "วันนี้")

sample มี 52 วันที่มีข้อมูลกระจายอยู่ 8 เดือน การบวกวันเท่ากันทั้งหมดจะทำให้ข้อมูลส่วนใหญ่ไม่อยู่ในช่วงล่าสุด สคริปต์จึงมี 2 โหมด:

| โหมด                                | พฤติกรรม                                                                                                                                                                    | ใช้เมื่อ                     |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------- |
| `--mode compress` (**ค่าเริ่มต้น**) | จับ 52 วันที่มีข้อมูล ไปวางที่ `[anchor − 51 วัน, anchor]` แบบเรียงลำดับเดิม → **1 วันที่มีข้อมูล = 1 วันปฏิทิน ต่อเนื่อง 52 วัน รวมวันนี้** เวลาในวัน (time-of-day) คงเดิม | ต้องการข้อมูลหนาแน่น ล่าสุด  |
| `--mode shift`                      | ขยับทุกทริปด้วยจำนวนสัปดาห์เท่ากัน (วันในสัปดาห์คงเดิม) ทริปสุดท้ายอยู่ที่ anchor หรือก่อนหน้าไม่เกิน 6 วัน ช่องว่างระหว่างวันคงเดิม                                        | ต้องการรักษาระยะห่างเวลาเดิม |

```powershell
python scripts/generate_data.py                                   # 52 วันล่าสุดถึงวันนี้
python scripts/generate_data.py --anchor-date 2026-10-12
python scripts/generate_data.py --window-days 30                  # บีบเหลือ 30 วัน
python scripts/generate_data.py --mode shift
python scripts/seed_mongo.py                                      # โหลดเข้า MongoDB ใหม่
```

ผลการรันล่าสุด (`risk_config.json`): anchor **2026-11-01** → ข้อมูลอยู่ระหว่าง **2026-09-11 … 2026-11-01 (UTC)** ซึ่งมีข้อมูลของ anchor ด้วย (ถ้าจะ demo ในวันอื่น ให้รันใหม่หรือตรึง `POC_NOW`)
`source_trip_start` เก็บเวลาเดิมปี 2021/2022 ไว้เพื่อตรวจย้อนกลับ

> ข้อควรระวัง: ทริปของ "วันนี้" ใน sample จบเวลาประมาณ 13:46 (เวลาไทย) ถ้ารันสคริปต์ก่อนเวลานั้น ข้อมูลของวันนี้จะมีเวลาในอนาคต สคริปต์จะแจ้งเตือน (NOTE) ให้ทราบ
> "เดือนนี้" ในคำถามหมายถึง **เดือนปฏิทิน** (วันที่ 1 → ตอนนี้) ส่วนปุ่มตัวอย่างใช้ "52 วันล่าสุด" เพื่อให้ครอบคลุมข้อมูลทั้งหมด

---

## 7. Alert code (ตารางที่ออกแบบเอง — แจ้งตามที่ตกลง)

เนื่องจากข้อมูลไม่มี alert code จริง จึงกำหนดเองเป็น 2 รูปแบบต่อ 1 รหัส (ทั้งคู่อยู่ในตาราง `alert_codes`):

* `alert_code` — อ่านง่าย: `<EVENT_TYPE>_L<level>` ใช้อ้างอิงใน `driver_events`, JSON tool call และ UI
* `alert_no` — เลขแบบ production (เหมือน `A0005` ในแผนภาพ): `A` + ลำดับประเภท 2 หลัก + level 2 หลัก เช่น `A0302` = SPEEDING level 2

ระดับ → severity: L1 = LOW (เตือน), L2 = MEDIUM (อันตราย), L3 = HIGH (วิกฤต)

> level 1 ของ HEADWAY / OVERTAKING / SPEEDING ยังมีรหัสในพจนานุกรม แต่ **ไม่เกิดเป็น event และน้ำหนัก 0** (ถือเป็นการขับปกติตาม i-DREAMS D6.1/D6.3, D-22/D-23) ส่วน FATIGUE และ HARSH level 1 ยังนับเป็น event

| ลำดับ | ประเภท         | ไทย              | คอลัมน์ต้นทาง                                | ค่าในหน้าต่างหมายถึง | alert_no (L1 / L2 / L3) |
| ----- | -------------- | ---------------- | -------------------------------------------- | -------------------- | ----------------------- |
| 01    | `HEADWAY`      | ขับตามชิด        | `iDreams_Headway_Map_level_{1,2,3}_sum`      | วินาที               | A0101 / A0102 / A0103   |
| 02    | `OVERTAKING`   | แซงผิดกฎ         | `iDreams_Overtaking_Map_…`                   | วินาที               | A0201 / A0202 / A0203   |
| 03    | `SPEEDING`     | ขับเร็วเกินกำหนด | `iDreams_Speeding_Map_…`                     | วินาที               | A0301 / A0302 / A0303   |
| 04    | `FATIGUE`      | ความเหนื่อยล้า (ประเมินจากเวลาขับ) | `iDreams_Fatigue_Map_…`                      | วินาที               | A0401 / A0402 / A0403   |
| 05    | `HARSH_ACCEL`  | เร่งกระชาก       | `DEM_evt_ha_lvl_{L,M,H}_sum` (L→1, M→2, H→3) | วินาทีใน state      | A0501 / A0502 / A0503   |
| 06    | `HARSH_BRAKE`  | เบรกกะทันหัน     | `DEM_evt_hb_lvl_…`                           | วินาทีใน state      | A0601 / A0602 / A0603   |
| 07    | `HARSH_CORNER` | เข้าโค้งแรง      | `DEM_evt_hc_lvl_…`                           | วินาทีใน state      | A0701 / A0702 / A0703   |

ยังไม่ได้ map (เพิ่มได้ภายหลัง): forward-collision warning, lane-departure, คนเดินถนนในโซนอันตราย, อัตราการเต้นหัวใจ (IBI)
ถ้ามี alert code จริงของระบบ ให้แก้ฟังก์ชัน `build_alert_codes()` ใน `scripts/generate_data.py` ที่เดียว

---

## 8. สูตร Risk Score (แบบง่ายและโปร่งใส — เปลี่ยนภายหลังได้)

ค่าคงที่ทั้งหมดอยู่ด้านบนของ `scripts/generate_data.py` และถูก export ไปที่ `risk_config.json`

```
penalty (iDreams maps) = Σ วินาทีที่อยู่ใน level L × W[L]                  W = {L1: 1, L2: 3, L3: 10}
                         (Headway / Overtaking / Speeding: ระดับ 1 = W 0 และไม่เป็น event ตาม i-DREAMS D6.1/D6.3 — D-22, D-23)
penalty (harsh events) = Σ วินาทีที่อยู่ใน level L × W[L]                  (DEM_*_sum เป็นวินาที ไม่คูณ 5 — D-14)
penalty_points(ทริป)   = ผลรวมสองส่วน

risk_score = min(100, 100 × (penalty_points / ชั่วโมงขับ) / RISK_SCALE)    RISK_SCALE = 14,600 คะแนน/ชั่วโมง (ปรับใหม่หลังแก้หน่วย harsh และ D-22/D-23 ให้ trip มัธยฐาน ≈ 50; เดิม 60,000)
risk_level = HIGH ถ้า ≥ 65 · MEDIUM ถ้า ≥ 40 · นอกนั้น LOW
```

* คะแนนรายทริปใช้ penalty และระยะเวลาของทริปนั้น ส่วน **คะแนนรายช่วงเวลา/รายคนขับ** (UC-01, UC-04) = `Σ penalty / Σ ชั่วโมง` ของทุกทริปในช่วง (ถ่วงน้ำหนักตามเวลา ไม่ใช่เฉลี่ยของค่าเฉลี่ย)
* `RISK_SCALE` **ปรับให้เข้ากับ sample ที่หนาแน่นมาก** เพื่อให้คะแนนกระจายตัว (คะแนนรายทริป: เฉลี่ย 54.9, มัธยฐาน 49.9, p25 = 36.5, p75 = 70.3; ทริป HIGH 187 / MEDIUM 258 / LOW 207 — ก่อนแก้ WP1 เป็น 139 / 335 / 178 เก็บไว้ที่ `reports/before_fix/`) ข้อมูลจริงต้องปรับใหม่
* สัดส่วน penalty รวมหลังแก้ (%): harsh cornering 33.2 · fatigue 22.7 · speeding 20.8 · harsh accel 8.8 · harsh brake 8.7 · headway 5.9 · overtaking 0.0 (รายละเอียดใน `reports/WP1_before_after.md`) trip ยาวถูกลงโทษจาก Fatigue ซึ่งผูกกับเวลาขับ ไม่ใช่พฤติกรรม
* "แนวโน้ม" ใน UC-01 เทียบกับช่วงก่อนหน้าที่ยาวเท่ากัน ต่างไม่เกิน ±3 คะแนนถือว่าทรงตัว

---

## 9. Governed API Tool Service

| ขั้น                   | การทำงาน                                                                                                               |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| 1. RBAC                | `risk_score / warning_history / event_log`: `manager`, `viewer` · `driver_ranking / trip_timeline`: `manager` เท่านั้น |
| 2. Input guard         | ปฏิเสธ `; -- ' " \` /* */`, คำสั่ง SQL/Mongo (`drop select union $where $regex …`) และวลี prompt injection ใน parameter ที่เป็น string |
| 3. Pydantic            | `extra="forbid"`, regex ทะเบียน `^\d{0,2}[ก-ฮ]{1,2}-\d{1,4}$`, enum ของ event_type, `limit ≥ 1`                        |
| 4. Required params     | แต่ละ tool ต้องมี `identity` (ทะเบียนหรือชื่อคนขับ) และ/หรือ `relative_time` ถ้าขาด → `MissingParams` → FB-03          |
| 5. Temporal normalizer | `app/timeparse.py` แปลงภาษาไทยเป็น UTC ISO 8601 (เช่น `52 วันล่าสุด`, `เมื่อวาน`, `ช่วงบ่ายเมื่อวาน`)                    |
| 6. Safety limit        | `limit = min(limit, 20)`; leaderboard ค่าเริ่มต้น 5; timeline เก็บ 20 episode ที่รุนแรงที่สุดแล้วเรียงตามเวลา          |
| 7. MongoDB Fleet Query | ใช้ read-only aggregation บน MongoDB (`driver_trip_histories`, `driver_events`) ผ่าน parameter binding ที่ปลอดภัย        |

ตัวอย่าง JSON tool call (รูปแบบเดียวกับแผนภาพ):
```json
{"tool_name": "event_log",
 "parameters": {"license_plate": "1ฉอ-7924", "event_type": "SPEEDING", "relative_time": "7 วันที่ผ่านมา"}}
```

### 9.1 การบันทึก Log และ Observability (Terminal Logging)

ระบบใช้ Python `logging` module บันทึกข้อมูลการทำงานลง Terminal แบบเรียลไทม์ พร้อม UTF-8 encoding บน Windows:
1. **LangGraph State Tracking (`app/graph.py`)**:
   - บันทึกการรับข้อมูล State (`user_text`, `role`, `thread_id`) เมื่อเริ่ม Turn
   - บันทึก State ของแต่ละโหนด: `extract_intent`, `resolve_context`, `call_tool`, `synthesize`, `fallback_gate`
   - บันทึกการตัดสินใจ Conditional routing (`route_after_intent`, `route_after_tool`, `route_fallback`)
   - บันทึกผลลัพธ์ Fallback (`FB-01` ถึง `FB-05`) และตัวนับ `fail_count`
2. **Governed API Stage-by-Stage Logging (`app/governed_api.py`)**:
   - บันทึกการตรวจสอบครบทั้ง 7 ขั้นตอน (แสดง `PASS` หรือ `REJECT` ชัดเจนในแต่ละสเต็ป)
   - บันทึกผลลัพธ์จากการ Query MongoDB (จำนวนเรคคอร์ดที่พบ และสถานะ empty data)

---

## 10. หน้า UI (หน้าเดียว)

เปิด `http://localhost:8000` — ซ้าย: ปุ่มเลือกคำถาม (จัดกลุ่ม Happy path / Fallback / Guardrails) ขวา: แชต ทะเบียน/วันที่ในปุ่มดึงมาจาก DB จึงมีข้อมูลเสมอ แต่ละคำตอบแสดงแท็ก **id ใหม่ + id เดิม**, UI component, ปุ่มตอบเร็ว (chips) และ trace ด้านบนมี badge ของ mock LLM, เวลา "now" จำลอง, dropdown **role** (เลือก `viewer` เพื่อดู GR-02 — ปุ่ม GR-02 สลับให้อัตโนมัติ) และปุ่มเริ่มบทสนทนาใหม่

ลำดับสาธิตที่แนะนำ
1. UC-04 → "↳ ถามต่อ: อันดับ 1 มีปัญหาอะไร" (memory) · 2. UC-05 timeline · 3. กด FB-01 สองครั้งติด → FB-05 Defer · 4. FB-02 → กดปุ่มตัวเลือก · 5. GR-01 SQL injection · 6. GR-02 role viewer

---

## 11. วิธีรัน

```powershell
cd work-space/chatbot-with-idream
pip install -r requirements.txt
docker compose up -d                 # Postgres 16 (localhost:5433, db idream_chat) + MongoDB 7.0 (localhost:27018, db idream_fleet)
python scripts/generate_data.py      # สร้าง CSV -> data/generated
python scripts/seed_mongo.py         # สร้าง collection + index + bulk load เข้า MongoDB
python tests/offline_test.py         # ไม่ต้องใช้ DB: intent / FB-06 / glossary
python tests/smoke_test.py           # ทุก scenario ผ่าน LangGraph (ต้องรัน Postgres + MongoDB และ seed แล้ว; ต้องได้ FAILED: 0)
python -m uvicorn app.main:app --port 8000
```
Environment variables: `DATABASE_URL` (Postgres checkpoint), `MONGO_URI`, `MONGO_DB`, `POC_NOW` (ตรึงเวลา "now" เช่น `2026-10-12T21:00:00+07:00`), `DASHBOARD_URL`

โครงสร้างไฟล์
```
chatbot-with-idream/
├─ docker-compose.yml  requirements.txt  README.md
├─ docs/POC_DESIGN.md                  ← เอกสารนี้
├─ scripts/generate_data.py            ← sample CSV → CSV ที่ shift เวลา + mapping + trips/events + alert codes + risk_config.json
├─ scripts/seed_mongo.py               ← สร้าง collection + index + bulk load เข้า MongoDB
├─ legacy/  db/schema.sql · scripts/load_db.py  ← ของเดิม (fleet data ใน Postgres) ไม่ได้ใช้แล้ว
├─ data/generated/*.csv|json
├─ app/  config · timeparse · governed_api · llm (mock) · knowledge (glossary) · graph (LangGraph) · chat_db · scenarios · main · static/index.html
├─ tests/  smoke_test.py · offline_test.py
└─ reports/  WP1_before_after.md · before_fix/ · after_fix_staging/ · charts/
```

---

## 12. ข้อจำกัดและประเด็นที่ยังเปิดอยู่

1. **Mock LLM** ใช้ keyword จึงแสดงให้เห็น flow ไม่ใช่คุณภาพ NLU ขั้นถัดไปคือ prompt + tool schema ของ LLM จริง
2. **สูตร risk และ scale** (หัวข้อ 8) เป็นค่าชั่วคราว ต้องได้ข้อมูลจากผู้เชี่ยวชาญ (น้ำหนักต่อ event, ต่อ km หรือ ต่อชั่วโมง)
3. **นิยาม event** (รวม episode ที่ห่างกัน 90 วินาที, harsh จากหน้าต่าง) เป็นสมมติฐาน และ alert code เป็นตารางที่ออกแบบเอง (หัวข้อ 7)
4. **FB-05 "หัวข้อเดียวกัน"**: ทำแบบง่าย คือนับ fallback ติดกัน 2 ครั้งใด ๆ (ไม่ได้ track หัวข้อ)
5. ไม่มี auth จริง `role` เป็น dropdown และ password ของ Postgres เป็นค่า default ของ docker
6. **น้ำหนักของ Fatigue** ในคะแนน (ตอนนี้ ~23% ของ penalty) และ trip ยาวถูกลงโทษจากเวลา ไม่ใช่พฤติกรรม ยังต้องตัดสินว่าจะคงที่ ลดลง หรือแยกรายงานเป็นอีกคอลัมน์
7. **น้ำหนัก harsh** ยังคงเดิมหลังแก้เป็นวินาที (harsh cornering ยัง 33% ของ penalty — R-10 ยังเปิด)
8. **Overtaking** ใน sample ไม่มี event เลย บอทตอบด้วย FB-06 อยู่แล้ว ยังเหลือแค่ตัดสินว่าจะเอาปุ่ม/ตัวอย่างหมวดนี้ออกจากรายการที่บอทแนะนำหรือไม่
9. `legacy/` (schema.sql, load_db.py) ย้ายออกจากส่วนที่ใช้งานแล้ว ถ้ายืนยันว่าไม่ต้องอ้างอิงแล้วลบทิ้งได้
10. Dashboard Guide (REQ-01), tool คำนวณ/กราฟ (REQ-05/06) และรายงานระดับกองรถ (REQ-08) เลื่อนไปรอบถัดไป
