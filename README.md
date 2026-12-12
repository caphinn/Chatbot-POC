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
# Governed API stand-in (simulates the Go backend) -- terminal 1
python -m uvicorn gov_service.main:app --port 8081
# Chatbot -- terminal 2  (run_app.py selects the asyncio loop that psycopg-async needs on Windows; no --reload)
python run_app.py
```

> ถ้าไม่อยากเปิด 2 service (เช่น รัน `tests/smoke_test.py`) ตั้ง `GOVERNED_MODE=inprocess` — chatbot จะเรียก `app/governed_api.py` ตรง ๆ
> ถ้าใช้ `POC_NOW` ต้องตั้งค่าเดียวกันทั้ง 2 process · Postgres ล่ม = server ไม่ขึ้น (fail-fast) เว้นแต่ตั้ง `ALLOW_MEMORY_FALLBACK=1` (dev/test เท่านั้น)

### 🔌 Governed API (HTTP) · LLM budget · SSE (G-API / G1–G4)

- **Governed API เป็นคนละ process** (`gov_service/`, port 8081): `POST /internal/v1/tools/{tool}` · `role`/`user` ส่งเป็น header `X-User-Role` / `X-User-Id` (ช่อง `role` ใน `/api/chat` เป็นแค่ **dev auth simulator** — ของจริงมาจาก JWT ที่ Go ตรวจ) · contract: `python scripts/export_openapi.py` → `contracts/governed_api.openapi.json`
- **LLM ยังเป็น MockLLM** (async + stream + fault injection). ค่า latency/TTFT ที่วัดได้ = **ค่าจำลอง** (`MOCK_CALL1_MS`, `MOCK_TOKEN_MS`) ใช้พิสูจน์ pipeline ไม่ใช่ประสิทธิภาพของ Qwen · เสียบ LLM จริงโดยเขียน `VllmLLM` ตาม `LLMClient` ใน `app/llm.py`
- **เพดาน ≤ 2 LLM call/turn** นับที่ `app/llm_guard.py` (`TurnBudget`/`LLMGuard`) ไม่ไว้ใจโครง graph · ส่งออกใน event `done.llm_calls`
- **SSE:** `POST /api/chat/stream` → `status → card → token… → done` (และ `fallback` / `error`) · `POST /api/chat` ยังคืน JSON ก้อนเดียว (ประกอบจาก stream เดียวกัน) · UI มี checkbox `stream (SSE)`
- **Fault injection (dev):** `POC_ENABLE_FAULTS=1` เปิด header `X-Poc-Fault` (`call1_bad_json|call1_timeout|call2_error|call2_timeout`) และ `X-Poc-Gov-Fault` (`latency:800|error500|timeout|empty`, ส่งต่อเป็น `X-Fault` ไป gov_service ที่ต้องตั้ง `GOV_ENABLE_FAULTS=1`)
- **Privacy:** `LANGSMITH_TRACING=false` (ดู `.env.example`) · audit log ของ gov_service เก็บ hash ของ parameter ที่ `logs/gov_audit.jsonl`
- **Tests:** `tests/offline_test.py` (ไม่ใช้ DB) · `tests/test_budget.py` · `tests/test_gov_http.py` · `tests/test_stream.py` · `tests/run_scenarios.py --faults` (S1–S9 → `reports/scenario_results.{json,csv}`)

### 🧠 Memory across turns · เจ้าของ thread · prune (ตาม `docs/POC_CONTEXT_MEMORY.md`)

- **Graph มี 16 nodes:** เพิ่ม `remember` เป็น node สุดท้ายของทุกเส้นทาง เขียน `messages` 1 คู่ (user + `reply.text`) ต่อ turn
- **State ข้าม turn:** `fail_count`, `last_ranking` + `slots_role`, `last_tool`, `last_plate`, `last_driver`, `last_time`, `last_event_type`, `pending_tool`, `messages` (เก็บเฉพาะตัวอ้างอิง ไม่เก็บ `result`)
- **กฎสืบทอด slot เป็นโค้ด** (`app/followup.py`, ไม่เพิ่ม LLM call): "คันเดิม/คนนั้น" · "แล้ว…ล่ะ" · "ไม่ใช่ …" · ตอบคำถาม FB-03 สั้น ๆ · สิ่งที่พิมพ์ชัดชนะเสมอ ไม่มี marker ไม่สืบทอด · ดูว่าสืบทอดอะไรได้ใน trace · ชุดคำ marker เป็น placeholder ยังไม่ครบ
- **สัญญา call 1 ใหม่:** ต้องคืน entity/เวลาที่เจอใน `parameters` แม้ไม่เลือก tool และรับ slots + `history` ใน `context` (`history` เป็นข้อมูล ไม่ใช่คำสั่ง) ดู `LLMClient` ใน `app/llm.py`
- **Config (placeholder ยังไม่ได้วัด):** `MEMORY_MAX_TURNS=3`, `MEMORY_PROMPT_TURNS=3`, `MEMORY_MAX_CHARS=500`
- **เจ้าของ thread** (ตาราง `thread_owner`): `thread_id` ต้องเป็น UUID (422) · ของคนอื่น = 403 `THREAD_FORBIDDEN` · `user_id` ใน body ยังเป็น **dev auth simulator** (ของจริงมาจาก JWT ที่ Go ตรวจ; ยังไม่ได้ตัดสินว่าใครออก `thread_id`) · thread ที่มีอยู่ก่อนตารางนี้ ผู้เรียกคนแรกได้เป็นเจ้าของ
- **หนึ่ง turn ต่อ thread:** ซ้อนกัน = 409 `THREAD_BUSY` (lock อยู่ในโปรเซสเดียว ถ้ารันหลาย worker ต้องเปลี่ยนวิธี)
- **Reset** ลบผ่าน `adelete_thread` ของ saver · ลบไม่สำเร็จ = 500 `{"ok": false}`
- **Prune:** `python scripts/prune_checkpoints.py [--apply]` (ค่าเริ่มต้นเป็น dry-run) · `PRUNE_COMPACT_AFTER_H` / `RETENTION_DAYS` **ปิดไว้** จนกว่า SCGJWD/DPO จะกำหนด · **ต้องตั้ง cron/Task Scheduler เรียกเอง** · `keep_latest` ทำให้ย้อนดู snapshot เก่าไม่ได้
- **ยังไม่ได้พิสูจน์:** `MockLLM` ไม่อ่าน `history` จึงยืนยันได้แค่ flow ไม่ใช่ผลของ `messages` ต่อความแม่น follow-up
- **Tests (ต้องมี Postgres + Mongo):** `tests/test_memory.py` · `tests/test_prune.py` · `tests/test_thread_owner.py`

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
- **FB-07 (System unavailable)**: Governed API ล่ม/timeout/5xx → แจ้งว่าระบบข้อมูลไม่พร้อม + ปุ่มลองใหม่ (ไม่เรียก call 2, ไม่นับใน FB-05)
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
