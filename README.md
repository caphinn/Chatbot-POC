# Driver Monitoring Assistant (i-Dreams Chatbot POC) 🚛

Proof of Concept (POC) ระบบ **AI Chatbot สำหรับติดตามและวิเคราะห์พฤติกรรมความเสี่ยงของคนขับรถบรรทุก (Driver Behavior & Risk Monitoring)** โดยใช้ข้อมูลตัวอย่างจาก i-Dreams (mock data ที่ทีมแปลงเพิ่ม ไม่ใช่ข้อมูลจริงของระบบ) และทำงานภายใต้สถาปัตยกรรม **Governed API + Dual Database (PostgreSQL + MongoDB) + LangGraph Flow**.

---

## 🏗️ สถาปัตยกรรมระบบ (System Architecture)

ระบบถูกออกแบบโดยแยกหน้าที่ของฐานข้อมูลและการควบคุมการเข้าถึงอย่างเคร่งครัด:

```
[ User Web UI / Chat Interface ]
               │  POST /api/chat {thread_id, text, role}
               ▼
   [ LangGraph StateGraph ]
         │  Session Checkpointer ──► PostgreSQL (Port 5433: idream_chat)
         │                           [checkpoints, checkpoint_blobs, checkpoint_writes]
         ▼
   1. Extract Intent (LLM) ──► {"tool_name", "parameters"}
         ▼
   2. Resolve Context ("อันดับ 1 มีปัญหาอะไร" ──► คนขับอันดับ 1 จาก memory)
         ▼
   3. Governed API Tool Service ──► ตรวจสอบสิทธิ์ & ปลอดภัยก่อนเข้าถึงข้อมูล
         ├─ RBAC (manager vs viewer)
         ├─ Input Guard (ป้องกัน SQL/Mongo & Prompt Injection)
         ├─ Pydantic Validation (ตรวจสอบ Format ทะเบียน/พารามิเตอร์)
         ├─ Temporal Normalizer (แปลง '52 วันล่าสุด', 'เมื่อวาน' เป็น UTC)
         └─ Safety Limit (จำกัดการดึงข้อมูลสูงสุด 20 รายการ)
               │
               ▼ Read-Only Aggregation
   [ MongoDB Fleet Data Store ] (Port 27018: idream_fleet)
         ├─ driver_trip_histories (652 trips, risk scores, telemetry)
         ├─ driver_events (119,397 granular risk events)
         └─ alert_codes (21 standard alert definitions)
               │
               ▼
   4. Synthesize Response (LLM) ──► Thai Natural Language + Rich UI Component
         ▼
[ Response with Data Cards, Timeline & Observability Trace ]
```

---

## 🚀 วิธีการติดตั้งและเริ่มใช้งาน (Quick Start Guide)

### ⚡ รันทุกอย่างในบล็อกเดียว (One-Click / Run All-in-One)
คัดลอกและวางคำสั่งทั้งหมดนี้ใน Terminal เพื่อเริ่มระบบตั้งแต่ต้นจนพร้อมใช้งาน:

```powershell
cd work-space/chatbot-with-idream
pip install -r requirements.txt
docker compose up -d
python scripts/generate_data.py
python scripts/seed_mongo.py
python -m uvicorn app.main:app --reload --port 8000
```

> 🌐 เปิดเบราว์เซอร์ไปที่: **`http://localhost:8000`** เพื่อเริ่มทดลองใช้งาน Chatbot

---

### 📋 คำอธิบายขั้นตอนแบบละเอียด (Step-by-step Details)

1. **ข้อกำหนดเบื้องต้น (Prerequisites)**:
   - Python 3.10+ (แนะนำ 3.11 หรือ 3.13)
   - Docker & Docker Compose (สำหรับรัน PostgreSQL และ MongoDB)

2. **บริการฐานข้อมูลที่เริ่มทำงาน (Docker)**:
   - **PostgreSQL**: `localhost:5433` (DB: `idream_chat`, User/Pass: `idream/idream`) — จัดเก็บ LangGraph Session Checkpoints
   - **MongoDB**: `localhost:27018` (DB: `idream_fleet`, User/Pass: `idream/idreampassword`) — จัดเก็บ Fleet Data (652 ทริป, 119k เหตุการณ์)

3. **การตรวจสอบการทำงานสด (Live Service Monitoring)**:
   - **FastAPI / Chatbot Log**: ดูแบบ Real-time บนหน้าต่าง Terminal ที่รัน `uvicorn` (แสดงทุก HTTP Request, Thread ID, และ Response Status)
   - **Database Logs**: รัน `docker compose logs -f` เพื่อดู Log ฝั่ง Postgres และ MongoDB สดๆ
   - **Web UI Trace Panel**: คลิกกางแถบ `🔎 trace` ใต้ทุกคำตอบบนหน้าเว็บเพื่อดู LangGraph Node transitions และ Governed API parameters ได้ทันที

---

## 🎯 Use Cases ที่ครอบคลุมใน POC

| รหัส | ชื่อ Use Case | แหล่งข้อมูล (MongoDB) | UI Component | คำถามตัวอย่าง |
|---|---|---|---|---|
| **UC-01** | **Driver Risk Score** | `driver_trip_histories` | Stat Tile + แท่งสถิติรายวัน | *"รายงาน risk score ของทะเบียน 9ชอ-9928 ใน 52 วันล่าสุด"* |
| **UC-02** | **Warning History** | `driver_events` (Level ≥ 2) | Alert Cards ตามระดับสี | *"หาประวัติการเตือนของทะเบียน 9ชอ-9928 ใน 52 วันล่าสุด"* |
| **UC-03** | **AI Event Log** | `driver_events` (ทุกระดับ) | Breakdown Bar + Event List | *"ทะเบียน 9ชอ-9928 ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา"* |
| **UC-04** | **Driver Ranking** | `driver_trip_histories` | Leaderboard Table + Bar | *"คนขับ 5 อันดับที่มีความเสี่ยงสูงสุดใน 52 วันล่าสุด คือใครบ้าง"* |
| **UC-05** | **Trip Timeline** | ทั้งสอง Collections | Trip Cards + Time Sequence | *"ขอดูรายละเอียดทั้งหมดของทริปวันที่ 8 ก.ย. ของทะเบียน 9ชอ-9928 เรียงตามเวลา"* |

---

## 🛡️ Guardrails & Fallbacks (ความปลอดภัยและระบบสำรอง)

- **FB-01 (Out-of-domain)**: ตอบปฏิเสธสุภาพและให้ตัวเลือกที่เกี่ยวข้อง เมื่อถามเรื่องนอกขอบเขต (เช่น "วันนี้อากาศเป็นไง")
- **FB-02 (Ambiguous)**: ขอความชัดเจนเมื่อผู้ใช้พิมพ์คำถามกว้างเกินไป (เช่น "ดูข้อมูลคนขับหน่อย")
- **FB-03 (Missing Params)**: แจ้งเตือนพารามิเตอร์ที่ขาดไปในครั้งเดียว (เช่น ทะเบียนรถ หรือ ช่วงเวลา)
- **FB-04 (No Data Found)**: แจ้งชัดเจนระหว่างกรณี *"ไม่พบทะเบียนในระบบ"* กับ *"ไม่มีทริปในช่วงเวลานี้"* พร้อมแนะนำปุ่มขยายช่วงเวลา
- **FB-05 (Repeated Failure Defer)**: เมื่อผู้ใช้พบข้อผิดพลาดติดต่อกัน 2 ครั้ง ระบบจะ Defer ส่งต่อไปยังแดชบอร์ดหรือผู้ดูแลระบบทันที
- **FB-06 (No such data)**: ถามเรื่องที่ชุดข้อมูลไม่มี (มือถือ บุหรี่ ละสายตา เตือนชนด้านหน้า หัวใจ แซง) → บอกตรงๆ + ตอบแบบใกล้เคียงสำหรับหาว/หลับตา (ความเหนื่อยล้า ซึ่งประเมินจากเวลาขับ) ไม่นับใน FB-05
- **Glossary**: ถาม "risk score คืออะไร / ข้อมูลนี้คืออะไร / level หมายถึงอะไร / ตอบเรื่องอะไรได้บ้าง" → ตอบจากข้อความคงที่ (`app/knowledge.py`) ไม่เข้า Governed API
- ทดสอบโดยไม่ต้องมีฐานข้อมูล: `python tests/offline_test.py`
- **GR-01 (Input Guard)**: สกัดกั้น SQL/Mongo Injection หรือรูปแบบ Prompt Injection ก่อนส่งไปยัง Query
- **GR-02 (RBAC Guard)**: ป้องกันไม่ให้ Role `viewer` เข้าถึงข้อมูลภาพรวมหรือจัดอันดับคนขับ (เฉพาะ `manager`)

---

## 🔍 Observability & Terminal Logging (การบันทึก Log บน Terminal)

ระบบรองรับการแสดงผลการทำงานแบบ Real-time บน Terminal ทั้งในฝั่ง **LangGraph StateGraph** และ **Governed API Pipeline**:

1. **LangGraph State Transitions (`app/graph.py`)**:
   - `[LangGraph] ──► Chat turn started`: ข้อมูลข้อความผู้ใช้, Session Thread ID, บทบาท (`role`)
   - `extract_intent`: ชื่อ Tool ที่สกัดได้, พารามิเตอร์เบื้องต้น, ค่า Confidence
   - `route_after_intent`: การตัดสินใจ Routing (ไป `resolve_context` หรือ `fallback_gate`)
   - `resolve_context`: การแปลงคำอ้างอิง (เช่น "อันดับ 1" เป็นชื่อคนขับจาก State Memory ของ Thread)
   - `call_tool`: การเรียกใช้งาน Governed API และสถานะผลลัพธ์ (`ok`, `missing`, `invalid`, `forbidden`, `empty`)
   - `synthesize`: ผลการสังเคราะห์คำตอบภาษาไทยและ UI Component ที่สร้างขึ้น
   - `fallback_*`: สถานะ Fallback เมื่อเกิดข้อผิดพลาด พร้อมตัวนับ `fail_count` (หากครบ 2 ครั้งจะตัดไป `fb_defer`)

2. **Governed API 7-Stage Pipeline (`app/governed_api.py`)**:
   - `[1/7 RBAC]`: ตรวจสอบสิทธิ์ของ Role (`PASS` หรือ `REJECT`)
   - `[2/7 Input Guard]`: ตรวจจับคำสั่ง SQL/Mongo/Prompt Injection
   - `[3/7 Pydantic]`: ตรวจสอบความถูกต้องของ Schema และ Format ทะเบียนรถ
   - `[4/7 Required Params]`: ตรวจสอบพารามิเตอร์บังคับ (`identity`, `relative_time`)
   - `[5/7 Temporal Normalizer]`: บันทึกการแปลงช่วงเวลาภาษาไทยเป็นช่วง Timestamp ISO 8601
   - `[6/7 Safety Limit]`: การจำกัดจำนวนข้อมูลไม่เกินเพดานความปลอดภัย (Max 20 รายการ)
   - `[7/7 Mongo Query]`: ผลการ Query แบบ Read-only และสถานะข้อมูลที่พบ

#### ตัวอย่าง Log ที่แสดงบน Terminal ขณะรันเซิร์ฟเวอร์:
```text
10:13:45 [INFO] [LangGraph] ──► Chat turn started (thread_id='demo-1', role='manager'): "รายงาน risk score ของทะเบียน 9ชอ-9928 ใน 52 วันล่าสุด"
10:13:45 [INFO] [LangGraph] extract_intent -> tool='risk_score', params={'license_plate': '9ชอ-9928', 'relative_time': '52 วันล่าสุด'}, confidence=1.0
10:13:45 [INFO] [LangGraph] route_after_intent -> 'resolve_context' (status='pending')
10:13:45 [INFO] [LangGraph] resolve_context -> no context needed
10:13:45 [INFO] [LangGraph] call_tool -> invoking Governed API 'risk_score' (role=manager)
10:13:45 [INFO] [GovernedAPI] ──► Invoking tool='risk_score' (role='manager') with params={'license_plate': '9ชอ-9928', 'relative_time': '52 วันล่าสุด'}
10:13:45 [INFO] [GovernedAPI] [1/7 RBAC] PASS (role='manager' allowed for 'risk_score')
10:13:45 [INFO] [GovernedAPI] [2/7 Input Guard] PASS (no injection patterns)
10:13:45 [INFO] [GovernedAPI] [3/7 Pydantic] PASS (validated params: {'license_plate': '9ชอ-9928', 'relative_time': '52 วันล่าสุด'})
10:13:45 [INFO] [GovernedAPI] [4/7 Required Params] PASS (all required present)
10:13:45 [INFO] [GovernedAPI] [5/7 Temporal Normalizer] PASS ('52 วันล่าสุด' -> 2026-08-21T00:00:00+07:00 .. 2026-10-12T21:00:00+07:00)
10:13:45 [INFO] [GovernedAPI] [6/7 Safety Limit] PASS (limit=20, max_cap=20)
10:13:45 [INFO] [GovernedAPI] [7/7 Mongo Query] Querying MongoDB for 'risk_score'...
10:13:45 [INFO] [GovernedAPI] [7/7 Mongo Query] Done (empty=False, plate_known=True)
10:13:45 [INFO] [LangGraph] call_tool -> Governed API returned status='ok' (empty=False)
10:13:45 [INFO] [LangGraph] route_after_tool -> 'synthesize' (status='ok')
10:13:45 [INFO] [LangGraph] synthesize -> generated component='stat_tile', use_case='UC-01'
10:13:45 [INFO] [LangGraph] ◄── Chat turn finished (status='ok', fail_count=0, comp='stat_tile', fallback=None)
```

---

## 📁 สารบัญเอกสารประกอบฉบับเต็ม (`docs/`)

ภายในโฟลเดอร์ [`docs/`](docs/) มีเอกสารอ้างอิงอย่างละเอียด:
- 📄 **[docs/POC_DESIGN.md](docs/POC_DESIGN.md)**: รายละเอียดการออกแบบทางเทคนิค, การ Reindex Use Cases, ตารางพจนานุกรม Alert Codes 21 ตัว, โครงสร้าง Collections และสูตรคำนวณ Risk Score
- 📊 **[docs/PRESENTATION_DATA_SUMMARY.md](docs/PRESENTATION_DATA_SUMMARY.md)**: สรุปข้อมูลสำหรับสไลด์และการนำเสนอ (Data lineage, Use Cases, ก่อน-หลังแปลงข้อมูล)
- 🔄 **[docs/DATA_TRANSFORMATION_SUMMARY.md](docs/DATA_TRANSFORMATION_SUMMARY.md)**: รายละเอียดขั้นตอนการ Clean และ Map ข้อมูลจากไฟล์ดิบ 52,770 แถว
- 📈 **[docs/DAILY_TIMESERIES_STATS.md](docs/DAILY_TIMESERIES_STATS.md)**: สถิติและกราฟแสดงแนวโน้มพฤติกรรมการขับขี่ตลอด 52 วัน
