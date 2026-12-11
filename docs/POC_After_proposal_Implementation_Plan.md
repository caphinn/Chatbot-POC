# Implementation Plan — Gap G1–G4 + Governed API (FastAPI) สำหรับ `Chatbot-POC`

> Person 2 (may) · Track 2 Level 3 · 2026-12-11 · ต่อจาก `Person2_Track2_A1_Research_Report.md` §3
> **ขอบเขตรอบนี้:** POC เน้น **flow** ไม่เน้นความแม่น → **ใช้ MockLLM ต่อไป** (ยังไม่ต่อ Qwen/vLLM) แต่ทำ interface/เพดาน/streaming ให้ "พร้อมเสียบ LLM จริง" ได้โดยไม่แก้ flow
> **หมายเหตุชื่อ:** "G1–G4" ในเอกสารนี้คือ **gap** จากรายงาน A.1 §3 (ไม่ใช่ hard gates G1–G4 ของ POC-1 ใน plan หลัก) — ในเอกสารนี้เรียก hard gates ว่า "Gate"
> **สถานะ:** แผน (ยังไม่ได้แก้โค้ด) — อ่านโค้ด `Chatbot-POC` แบบ read-only แล้ว เขียนโค้ดจริงในเครื่องของคุณเอง

---

## 0. สรุป

| รหัส | งาน | ผลที่ได้ | พึ่งกัน |
|---|---|---|---|
| **G-API** (ใหม่) | หุ้ม Governed API ด้วย FastAPI แยก process จำลอง Go backend + `governed_client` ฝั่ง chatbot | Chatbot เรียก Governed API ผ่าน HTTP เหมือนของจริง, มี contract (OpenAPI) ให้ฝั่ง Go ทำตาม | ทำก่อน (G3/G4 ใช้ async client) |
| **G1** | LLM ยังเป็น **MockLLM** แต่จัด interface ใหม่: async, stream, จำลอง latency/fault, เสียบ `VllmLLM` ทีหลังได้ | flow/SSE/เพดานทดสอบได้ครบโดยไม่มี GPU | — |
| **G2** | ตัวนับ + เพดาน LLM call ≤ 2 ต่อ turn (นับที่ชั้น LLM client ไม่เชื่อ graph) + กติกาเมื่อ call พัง | พิสูจน์ได้ว่า ≤ 2 จริง, ส่ง `llm_calls` ออกใน `done` | G1 |
| **G4** | `AsyncPostgresSaver` + connection pool, ไม่ fallback เงียบ ๆ | รองรับหลาย request พร้อมกัน, state ไม่หายเงียบ | ก่อน G3 |
| **G3** | SSE streaming: `status → card → token → done` + จัดการ client หลุด | ครบ S1, S8, S9 | G-API, G1, G2, G4 |

**ลำดับทำ:** G-API → G1 → G2 → G4 → G3 → รัน scenario S1–S9 (§8) · ประมาณงานรวม **~4 วันทำงาน** (ประมาณการของผู้เขียนแผน ยังไม่ได้ยืนยันกับขนาดโค้ดจริง)

**หลักการ:** (1) ไม่แก้ logic ของ Governed API เดิม (`app/governed_api.py` 7 ขั้น) — แค่หุ้ม (2) ทุกอย่างรันในเครื่อง ไม่ส่งข้อมูลออก (3) ทุก fallback ยังเป็น template 0 LLM call (4) แต่ละ step ต้องรัน `tests/offline_test.py` เดิมให้ผ่านก่อน commit

---

## 1. สถานะปัจจุบัน (จากโค้ดที่อ่านแล้ว)

- `graph.py`: node แบบ **sync** ทั้งหมด, `GRAPH.invoke(...)`; `call_tool` เรียก `governed_api.execute()` ตรง ๆ (in-process, ต่อ Mongo เอง); `synthesize` สร้าง **card + ข้อความ + memory** ในโหนดเดียว
- `llm.py`: `LLMClient` Protocol 2 เมธอด (sync), `MockLLM` rule-based; `get_llm()` รองรับเฉพาะ `mock`
- `chat_db.py`: **connection sync เดียว** ใช้ร่วมทุก request; ถ้า Postgres ไม่พร้อมจะ **สลับเป็น MemorySaver เงียบ ๆ**
- `main.py`: `POST /api/chat` คืน JSON ก้อนเดียว; `role` มาจาก request body
- `governed_api.execute()`: RBAC → guard → Pydantic → required → temporal → limit → Mongo; โยน `MissingParams / InvalidParam / Forbidden`
- `requirements.txt`: `langgraph>=0.2` (ไม่ pin), ไม่มี `httpx`, `sse-starlette`, `psycopg-pool`

**Step 0 ก่อนเริ่ม (30 นาที):**
- [ ] สร้าง branch ใหม่จาก `feat/poc-after-proposal` (เช่น `feat/g1-g4-flow`)
- [ ] `pip show langgraph langgraph-checkpoint-postgres psycopg` แล้วจดเวอร์ชัน → **pin** ใน `requirements.txt`
- [ ] ยืนยัน Python ≥ 3.11 (`python --version`)
- [ ] รัน `python tests/offline_test.py` ให้ผ่านเป็น baseline

---

## 2. G-API — หุ้ม Governed API ด้วย FastAPI (จำลอง Go backend)

**เป้าหมาย:** ให้ chatbot เรียก Governed API เหมือนที่จะเรียก Go จริง: ข้าม process, ผ่าน HTTP, auth/role มาจาก header ที่ "gateway" ใส่ให้ (ไม่ใช่จาก LLM/ข้อความผู้ใช้), มี timeout/error code/audit และมี OpenAPI contract ส่งให้คนทำ Go

### 2.1 Layout

```
Chatbot-POC/
  gov_service/                 # [ใหม่] จำลอง Governed API ฝั่ง Go
    main.py                    #   FastAPI app (port 8081)
    schemas.py                 #   request/response/error models → ออก OpenAPI
    audit.py                   #   audit log (JSONL) จำลอง "audit log" ของจริง
    faults.py                  #   inject latency/error (dev เท่านั้น)
  app/
    governed_api.py            # [คงเดิม] domain logic 7 ขั้น — gov_service เรียกใช้
    governed_client.py         # [ใหม่] httpx AsyncClient ฝั่ง chatbot → map error กลับเป็น exception เดิม
  contracts/governed_api.openapi.json   # [generate] ส่งให้ Go owner
```

### 2.2 Contract (ร่าง — ต้องยืนยันกับคนทำ Go)

| หัวข้อ | ข้อเสนอ |
|---|---|
| Endpoint | `POST /internal/v1/tools/{tool_name}` (tool = `risk_score`, `warning_history`, `event_log`, `driver_ranking`, `trip_timeline`) |
| Request body | `{"parameters": {...}}` — พารามิเตอร์ที่ LLM เลือก (ผ่าน validate ฝั่ง chatbot เบื้องต้นแล้ว) |
| Header (service→service) | `Authorization: Bearer <service-token>` (จำลอง), `X-Request-Id`, `X-Thread-Id` |
| Header (identity — **Go ใส่จาก JWT ผู้ใช้**) | `X-User-Id`, `X-User-Role` (`manager`/`viewer`) — chatbot ส่งต่อค่าที่ได้รับ ไม่ให้ LLM กำหนด |
| 200 | `{tool, params, period, empty, plate_known, data}` (ตรงกับ `ToolResult` ปัจจุบัน; `pipeline` ส่งเฉพาะโหมด debug) |
| 422 | `{"code":"MISSING_PARAMS","fields":["identity","relative_time"]}` → `MissingParams` |
| 400 | `{"code":"INVALID_PARAM","sub":"INJECTION\|TIME\|VALIDATION\|UNKNOWN_TOOL","message":"..."}` → `InvalidParam` |
| 403 | `{"code":"FORBIDDEN","message":"..."}` → `Forbidden` |
| 5xx / timeout | `UPSTREAM_ERROR` → chatbot ตก fallback (ไม่ retry ใน POC) |

> **Pydantic ใครถือ?** slide เขียน "ตรวจ (Pydantic)" แต่ Governed API อยู่ใน Go → แผนนี้ให้ **stub (แทน Go) เป็นผู้ตรวจจริง (authoritative)** ส่วนฝั่ง chatbot ตรวจแค่ "tool อยู่ใน allow-list + key พารามิเตอร์ที่รู้จัก" เพื่อเลี่ยงยิง API ฟรี — เป็น **คำถามเปิดต้องคุยกับ Go owner** (§9)

### 2.3 งานย่อย

- [ ] **`gov_service/schemas.py`** — Pydantic models: `ToolRequest`, `ToolResponse`, `ErrorBody` (ให้ FastAPI สร้าง OpenAPI)
- [ ] **`gov_service/main.py`**
  - route เดียว `POST /internal/v1/tools/{tool_name}` เรียก `app.governed_api.execute(tool, params, role=<X-User-Role>)`
  - `try/except` → แปลง `MissingParams/InvalidParam/Forbidden` เป็น status/ body ตามตารางข้างบน; exception อื่น → 500 `UPSTREAM_ERROR` (ห้ามคืน stack trace)
  - dependency `auth`: ตรวจ Bearer ตรงกับ env `GOV_SERVICE_TOKEN` (ไม่ตรง → 401); ตรวจว่ามี `X-User-Role`
  - `GET /healthz` (ping Mongo)
  - เขียน audit ทุก request: `{ts, request_id, user_id, role, tool, params_hash, status, duration_ms}` ลงไฟล์ JSONL (**ไม่เก็บค่า parameter ดิบถ้าเป็นข้อมูลละเอียดอ่อน — เก็บ hash**; เรื่องนี้ต้องยืนยันกับ P5/PDPA)
- [ ] **`gov_service/faults.py`** — อ่าน header `X-Fault` (เปิดเฉพาะ `GOV_ENABLE_FAULTS=1`): `latency:800`, `error500`, `timeout` (sleep > client timeout), `empty` → ใช้กับ S5/S7
- [ ] **`app/governed_client.py`**
  - `httpx.AsyncClient` ตัวเดียวทั้ง process (สร้างใน lifespan), `timeout=httpx.Timeout(5.0, connect=1.0)`
  - `async def call_tool(tool, params, *, role, user_id, request_id, thread_id) -> ToolResult-like dict`
  - แปลง response กลับเป็น exception เดิม (`MissingParams`, `InvalidParam`, `Forbidden`) → **`graph.call_tool` เปลี่ยนแค่บรรทัดเรียก** `await governed_client.call_tool(...)`; timeout/5xx → raise `GovernedUnavailable` → map เป็น status ใหม่ `upstream_error` → `fallback_gate` (ใช้ FB-04 ข้อความ "ดึงข้อมูลไม่สำเร็จ ลองใหม่" หรือ GR-01 ตามที่ตกลง)
  - ใส่ `X-Request-Id` ทุกครั้ง (ใช้เชื่อม trace กับ audit)
- [ ] **สวิตช์โหมด** `GOVERNED_MODE=http|inprocess` (ดีฟอลต์ `http`) — `inprocess` คงไว้ให้ `offline_test.py`/`smoke_test.py` เดิมรันได้ (ไม่ต้องยกสอง service)
- [ ] **`role` จาก body:** POC UI ยังส่ง `role` ใน `/api/chat` ได้ แต่ให้เป็น "dev auth simulator" ชัด ๆ (เช่น แปลงเป็น `X-User-Role` ตอนเรียก gov_service) — จดใน README ว่าของจริงมาจาก JWT ที่ Go ตรวจ
- [ ] **Export contract:** `python -c "import json; from gov_service.main import app; json.dump(app.openapi(), open('contracts/governed_api.openapi.json','w'), ensure_ascii=False, indent=2)"` → ส่งให้ Go owner
- [ ] `docker-compose.yml`: เพิ่ม service `governed-api` (port 8081, depends_on Mongo) + env `GOVERNED_API_URL=http://localhost:8081`
- [ ] `requirements.txt`: เพิ่ม `httpx`

**ทดสอบ (G-API):**
- [ ] สั่ง 5 tool ผ่าน HTTP ได้ผลเท่ากับ in-process (เทียบ JSON ของ `execute()` ตรง ๆ)
- [ ] role `viewer` เรียก `driver_ranking` → 403 → chatbot แสดง GR-02
- [ ] ขาด plate/เวลา → 422 + `fields` ครบ → FB-03 ถามรวมครั้งเดียว
- [ ] พารามิเตอร์มี SQL/prompt injection → 400 `INJECTION` → GR-01
- [ ] `X-Fault: timeout` → client ตัดที่ 5 วินาที → fallback ไม่ค้าง
- [ ] audit มีบรรทัดต่อ request และ `request_id` ตรงกับ trace ฝั่ง chatbot

---

## 3. G1 — MockLLM ต่อไป แต่เตรียมให้เสียบ LLM จริงได้

**เป้าหมาย:** ไม่แตะ logic เลือก tool ของ mock (regex เดิม) แต่ทำให้มัน **แสดงพฤติกรรมของ LLM จริงด้านเวลา/stream/ความผิดพลาด** เพื่อให้ G2/G3 ทดสอบได้ และเมื่อมี Qwen แค่เขียน `VllmLLM` ตัวเดียว

### 3.1 Interface ใหม่ (`app/llm.py`)

```python
class LLMClient(Protocol):
    name: str
    async def extract_intent(self, text: str, context: dict) -> dict:
        """call 1 → {"tool_name": <tool | "glossary" | "no_such_data" | "ambiguous" | None>,
                     "parameters": {...}, "confidence": float, "candidates"?: [...]}"""
    def synthesize_stream(self, tool: str, params: dict, period: dict | None, data: dict) -> AsyncIterator[str]:
        """call 2 → yield ข้อความไทยทีละชิ้น"""
```

- `tool_name=None/ambiguous/glossary/no_such_data` ของ mock **คือ pseudo-tool ที่ใช้แทนทางออก** — ตรงกับข้อเสนอ `tool_choice="required"` + `out_of_domain`/`clarify` ในรายงาน §R-L3-5 → ตอนมี LLM จริง contract ผลลัพธ์ call 1 ไม่ต้องเปลี่ยน
- เพิ่ม **`Call1Result` (Pydantic)** ตรวจรูป output ของ call 1 (tool อยู่ใน allow-list, `parameters` เป็น dict, ไม่มี key แปลก) → ใช้กับทั้ง mock และ LLM จริง; ไม่ผ่าน = ถือว่า "JSON พัง" (ดู G2)

### 3.2 งานย่อย

- [ ] **แยก template ออกจาก LLM:** ย้ายตรรกะข้อความของ `MockLLM.synthesize` ไปเป็น `app/templates.py::template_text(tool, params, period, data)` (ฟังก์ชัน deterministic ไม่ใช่ LLM) → `MockLLM.synthesize_stream` เรียกฟังก์ชันนี้แล้วหั่นเป็นชิ้น และ **ใช้เป็นข้อความสำรองเมื่อ call 2 พัง** (G2) — ตอนมี Qwen จริง ฟังก์ชันนี้คือ fallback ของ call 2
- [ ] `extract_intent` เป็น `async` (ตัว mock คำนวณทันที แต่ `await asyncio.sleep(MOCK_CALL1_MS/1000)`)
- [ ] `synthesize_stream` หั่นข้อความไทยทีละ ~4 ตัวอักษร (ไทยไม่มีเว้นวรรค) ระหว่างชิ้น `await asyncio.sleep(MOCK_TOKEN_MS/1000)` → ให้วัด TTFT และทดสอบ cancel กลางสตรีมได้จริง
- [ ] **Fault injection (dev):** env/ฟิลด์ `MOCK_FAULT` = `call1_bad_json` | `call1_timeout` | `call2_error` | `call2_timeout` (ใช้ใน S7); เปิดได้ผ่าน env หรือ header `X-Poc-Fault` เฉพาะเมื่อ `POC_ENABLE_FAULTS=1`
- [ ] Env ปรับเวลา: `MOCK_CALL1_MS` (ดีฟอลต์ 300), `MOCK_TOKEN_MS` (ดีฟอลต์ 30)
- [ ] `get_llm()`: คง `mock`; เพิ่มกิ่ง `vllm` ที่ **raise `NotImplementedError("ทำหลังมี endpoint จาก P1")`** พร้อม docstring ระบุสัญญา (call 1: `tool_choice="required"` + pseudo-tools, `time_phrase` ดิบ; call 2: stream) — ไม่เขียนโค้ดจริงรอบนี้
- [ ] README: ระบุชัดว่า latency/TTFT ที่วัดจาก mock = **ค่าจำลอง** ใช้พิสูจน์ "pipeline" ไม่ใช่ผลประสิทธิภาพของ Qwen

**ทดสอบ (G1):**
- [ ] `offline_test.py` เดิมผ่านทั้งหมด (พฤติกรรมเลือก tool ไม่เปลี่ยน)
- [ ] `template_text` ให้ข้อความตรงกับที่ mock เคยตอบ (snapshot ทั้ง 5 tool)
- [ ] `MOCK_FAULT=call1_bad_json` → `Call1Result` ปฏิเสธ → ตกเส้นที่กำหนดใน G2

---

## 4. G2 — ตัวนับและเพดาน LLM call ≤ 2

**ข้อเท็จจริงของ POC:** graph ไม่มี cycle และแต่ละ LLM node รันครั้งเดียว → เพดาน 2 "เป็นจริงโดยโครงสร้าง" แต่ **ไม่มีใครนับ/บังคับ** → ทำให้ (1) พิสูจน์ได้ (2) กันพังเมื่อเพิ่ม retry/loop ภายหลัง

### 4.1 ออกแบบ

```python
# app/llm_guard.py
class LLMBudgetExceeded(Exception): ...
class TurnBudget:                      # 1 อันต่อ 1 turn
    def __init__(self, max_calls=2): self.max, self.used, self.log = max_calls, 0, []
    def take(self, label: str):        # เรียกก่อนยิง LLM ทุกครั้ง
        if self.used >= self.max: raise LLMBudgetExceeded(label)
        self.used += 1; self.log.append(label)

class LLMGuard:                        # ห่อ LLMClient — จุดเดียวที่ node ใช้เรียก LLM
    def __init__(self, llm): self.llm = llm
    async def call1(self, budget, text, ctx):  budget.take("call1"); ...validate Call1Result...
    async def call2_stream(self, budget, *a):  budget.take("call2"); async for c in self.llm.synthesize_stream(*a): yield c
```

- `TurnBudget` สร้างใน `chat_stream()` ต่อ turn แล้วส่งให้ node ผ่าน `config["configurable"]["budget"]` (node รับ `config: RunnableConfig`)
- **ไม่ไว้ใจ graph:** นับที่ `LLMGuard` เท่านั้น — node ไม่มีทางเรียก `llm.*` ตรง (ลบ `llm = get_llm()` ระดับโมดูลใน `graph.py` แล้วใช้ `guard`)
- **สำรอง:** ถ้าพบว่า LangGraph ไม่ส่ง object ใน `configurable` ผ่านโหนด/ถูก serialize ลง checkpoint ให้เปลี่ยนไปใช้ `contextvars.ContextVar` (ต้องทดสอบ — ดู §9)
- เพิ่ม state `llm_calls: int` (per-turn) เขียนจาก `budget.used` ตอนท้าย turn → ใส่ใน trace, response และ event `done`

### 4.2 กติกาเมื่อ call พัง (ต้องไม่เกิน 2 ไม่ retry)

| เหตุการณ์ | พฤติกรรม | ใช้เส้นทางเดิม |
|---|---|---|
| call 1 คืน JSON พัง / ไม่ผ่าน `Call1Result` | **ไม่ retry** → status `ambiguous` (FB-02) + trace `llm_error:bad_json` | `fallback_gate → fb_ambiguous` |
| call 1 timeout/error | ส่ง event `error` (ไม่ fatal) → status `ambiguous` (FB-02) + trace `llm_error:timeout` | เหมือนกัน |
| call 2 timeout/error/พังกลางสตรีม | ใช้ `template_text(...)` ส่งเป็นข้อความแทน, `reply.degraded=true`, **card ส่งไปแล้ว** | ไม่ผ่าน fallback (ข้อมูลถูกต้องครบ) |
| node ใดพยายามเรียกครั้งที่ 3 | `LLMBudgetExceeded` → log error + ตกเส้น FB (ไม่ควรเกิด — ถ้าเกิดคือ bug) | `fallback_gate` |

> ตัดสินใจรอบนี้ให้ call 1 พัง → FB-02 (นับเข้า FB-05 ตามเดิม) — **ถ้าทีมอยากให้เป็น fallback แยก (เช่น "ระบบ AI ไม่พร้อม") ให้แจ้ง** ไม่กระทบโครง

### 4.3 งานย่อย

- [ ] `app/llm_guard.py` (ข้างบน) + `Call1Result`
- [ ] `graph.py`: `extract_intent` / `synthesize` ใช้ `guard` + `budget`; ใส่ `llm_calls` ใน state/trace
- [ ] `config.py`: `LLM_CALL_BUDGET = 2`; ตั้ง `recursion_limit` ตอน invoke เป็นค่าต่ำชัดเจน (เช่น 12; graph ยาวสุดราว 6 node ต่อ turn) — **ไม่ใช่ตัวนับ LLM** แค่กัน loop
- [ ] ตั้ง `LANGSMITH_TRACING=false` ใน `.env.example`/docker-compose (PDPA) + เทสต์ว่าไม่มี egress (§8)

**ทดสอบ (G2):**
- [ ] ทุก scenario S1–S7: `llm_calls ≤ 2`; fallback ล้วน (FB-01/03/04/05/06, glossary) = **0 หรือ 1 call** ตามเส้นทาง (glossary/no_such_data ใช้ call 1 เท่านั้น)
- [ ] unit test: เรียก `budget.take` 3 ครั้ง → `LLMBudgetExceeded`
- [ ] fault `call1_bad_json`/`call1_timeout`/`call2_timeout` → ไม่มี call ที่ 3 เกิดขึ้น (นับจาก `budget.log`)
- [ ] monkeypatch ให้ node เรียก LLM เพิ่ม → test ต้อง fail (ยืนยันว่าตัวนับทำงานจริง)

---

## 5. G4 — Postgres แบบ async + pool, ไม่สลับ MemorySaver เงียบ ๆ

> ทำ **ก่อน G3** เพราะ `astream`/node async ใช้ `AsyncPostgresSaver`

### 5.1 งานย่อย

- [ ] `requirements.txt`: เพิ่ม `psycopg-pool`; ใช้ `psycopg[binary]`, `langgraph-checkpoint-postgres` (pin เวอร์ชัน)
- [ ] **`chat_db.py` เขียนใหม่:**
  - `AsyncConnectionPool(conninfo=DSN, min_size=2, max_size=10, kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0}, open=False)`
  - `AsyncPostgresSaver(pool)`; `await saver.setup()` **ครั้งเดียวตอน startup** (ใน FastAPI `lifespan`)
  - `async def delete_thread(thread_id)` ใช้ pool เดียวกัน (ลบ 3 ตารางเหมือนเดิม)
  - `async def ping()` สำหรับ `/healthz`
- [ ] **ลบ fallback เงียบ:** ถ้าเชื่อม Postgres ไม่ได้ตอน startup → **fail-fast** (log error, process ไม่ขึ้น) ยกเว้นตั้ง `ALLOW_MEMORY_FALLBACK=1` โดยชัดแจ้ง (ใช้แค่ dev/test) และถ้าใช้ต้อง log WARN ทุก turn + ใส่ `state_backend:"memory"` ใน `/api/meta`
- [ ] ระหว่างรันถ้า Postgres หลุด → turn นั้นส่ง event `error` `{code:"STATE_UNAVAILABLE"}` (ยังไม่ทำ degrade-to-stateless — เป็นเรื่อง D-L7-9)
- [ ] `main.py`: `lifespan` เปิด/ปิด pool, เปิด `httpx.AsyncClient`, สร้าง graph (compile) หลัง saver พร้อม → ย้าย `GRAPH = build_graph()` จากระดับโมดูลเป็นการสร้างใน lifespan
- [ ] `GET /healthz`: ตรวจ Postgres (ping), Governed API (`/healthz`), (Mongo ผ่าน gov_service) → 200/503
- [ ] `/api/reset` เป็น async
- [ ] (ลำดับรอง, ทำถ้าเหลือเวลา) ลดขนาด state ที่ checkpoint: ไม่เก็บ `result` เต็ม/`trace` ใน state ข้าม turn (เก็บเฉพาะ `last_ranking`, `last_time`, `fail_count`) — ต่อกับ gap G6

> **ข้อควรระวังบน Windows (ผู้ใช้รันบน Windows):** psycopg แบบ async ใช้ไม่ได้กับ `ProactorEventLoop` — ต้องใช้ `SelectorEventLoop` (เช่น ตั้ง `asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())` ใน entry script ก่อนสตาร์ท uvicorn และเลี่ยง `--reload` ที่ตั้ง loop เอง) หรือรันใน Docker/WSL — **ต้องทดสอบจริง** (ผมยังไม่ได้ยืนยันกับเวอร์ชันที่ pin)

**ทดสอบ (G4):**
- [ ] ปิด Postgres ตอน startup → process ไม่ขึ้นพร้อม error ชัด (ไม่ใช่ใช้ MemorySaver เงียบ)
- [ ] 5 request พร้อมกัน (thread_id ต่างกัน) ไม่ต่อคิวกันที่ connection เดียว (เทียบเวลารวมกับของเดิม)
- [ ] restart service แล้ว thread เดิมยังมี `fail_count`/`last_ranking` (กู้ state ได้)
- [ ] 2 thread พร้อมกันไม่ปน state (S9)
- [ ] ตั้ง `ALLOW_MEMORY_FALLBACK=1` → มี WARN และ `/api/meta` บอกว่าใช้ memory

---

## 6. G3 — SSE Streaming

### 6.1 Event contract (ใช้ตามรายงาน A.1 §R-L3-6 — เหมือนกันทั้ง LangGraph/Pi)

| event | ส่งเมื่อ | payload |
|---|---|---|
| `status` | เริ่มเข้าใจคำถาม / กำลังดึงข้อมูล | `{stage:"understanding"\|"fetching", tool?}` |
| `card` | ได้ผลจาก Governed API (**ก่อน** call 2) | `{component:{type,...}, chips?}` |
| `token` | call 2 สตรีม | `{delta}` |
| `fallback` | เส้นทาง FB/glossary (ไม่มี LLM call 2) | `{id, text, component?, chips}` |
| `error` | ข้อผิดพลาดที่ผู้ใช้เห็นได้ | `{code, text}` |
| `done` | จบ turn | `{trace_id, llm_calls, fail_count, degraded?}` |

รูปแบบสาย: `event: token\ndata: {"delta":"…"}\n\n` · `status`/`card`/`token`/`done` ส่งผ่าน LangGraph **`custom` stream** ทั้งหมด (uniform; ไม่พึ่ง `messages` mode เพราะ mock ไม่ใช่ chat model และมีรายงานว่า `messages` mode ไม่ stream ในบางกรณี) · `fallback` สร้างจาก `updates` ของ node `fb_*`/`glossary`

### 6.2 เปลี่ยน graph

```
call_tool ─ok→ build_card ─→ synthesize ─→ END        (build_card = node ใหม่)
          └─ไม่ ok→ fallback_gate → fb_* → END
```

- **`build_card` (ใหม่):** สร้าง `component` + chips + use_case จาก `result` (โค้ด ไม่ใช่ LLM) → **emit `card`** → อัปเดต memory (`fail_count=0`, `last_ranking`, `last_time`) — ย้ายมาจาก `synthesize` เพื่อให้ memory/การ์ด **ยังถูกต้องแม้ call 2 ล้ม**
- **`synthesize`:** เหลือแค่ call 2: `async for chunk in guard.call2_stream(...)` → `writer({"event":"token","delta":chunk})`; รวมเป็น `reply.text`; ถ้าพัง → ข้อความจาก `template_text` + `degraded=true`
- nodes ที่ทำ I/O ทำเป็น **`async def`** (`extract_intent`, `call_tool`, `build_card`, `synthesize`); node ที่เป็น template ล้วน (fb_*) คงเป็น sync ได้
- node รับ `writer: StreamWriter` เป็น **พารามิเตอร์** (ไม่ใช้ `get_stream_writer()` เพื่อเลี่ยงข้อจำกัด async บน Python < 3.11)
- `route_after_tool`: ok → `build_card` (แทน `synthesize`); เพิ่ม status `upstream_error` ไปทาง `fallback_gate` (ตามข้อ G-API)
- ผลคือ graph = 14 node, 3 router (นับ `build_card` เพิ่ม 1)

### 6.3 งานย่อย

- [ ] `app/events.py`: ฟังก์ชัน `sse(event, data)` (จัดรูป), dataclass/Pydantic ของ payload, ตัวแปลง `updates` → `fallback`
- [ ] `graph.py`: เพิ่ม `build_card`, ปรับ `synthesize`, ทำ node async + `writer`, แก้ `build_graph()` (edge/conditional edges), เพิ่ม `chat_stream(thread_id, text, role, user_id)` เป็น **async generator**:
  ```python
  async def chat_stream(...):
      budget = TurnBudget(config.LLM_CALL_BUDGET)
      yield sse("status", {"stage": "understanding"})
      async for mode, chunk in GRAPH.astream({...}, config={"configurable": {"thread_id": tid, "budget": budget},
                                                            "recursion_limit": 12},
                                             stream_mode=["custom", "updates"]):
          ...  # custom → ส่งต่อ; updates จาก fb_*/glossary → fallback event
      yield sse("done", {"llm_calls": budget.used, ...})
  ```
- [ ] `main.py`: `POST /api/chat/stream` ด้วย `sse-starlette` `EventSourceResponse` (`ping=15`); วน `async for` แล้วตรวจ `await request.is_disconnected()`; ใน `finally` เรียก `aclose()` ของ stream + log `cancelled` และ `llm_calls` ที่ใช้ไป
- [ ] คง `POST /api/chat` (JSON ก้อนเดียว) ไว้โดยให้ **ดึง stream มาประกอบเป็น reply สุดท้าย** → UI เดิม/`smoke_test.py` ใช้ต่อได้
- [ ] `static/index.html`: เพิ่มโหมด stream (ใช้ `fetch` + `ReadableStream` เพราะ `EventSource` ส่ง POST ไม่ได้) แสดง status → card → ข้อความที่ทยอยมา — **ส่วน UI ทำน้อยที่สุด** แค่พอดู event ครบ
- [ ] `relay` จำลอง Go (ไม่บังคับรอบนี้): สคริปต์/route เล็ก ๆ (FastAPI หรือ Go ถ้าถนัด) ที่ proxy SSE โดยไม่ buffer เพื่อลองว่า event ผ่านสายครบ — **หมายเหตุ:** ถ้าเขียนด้วย Go ให้ใช้ `httputil.ReverseProxy` และอย่าห่อ `ResponseWriter` จนเสีย `http.Flusher`; ปิด compression
- [ ] `requirements.txt`: เพิ่ม `sse-starlette`

**ข้อควรระวังเรื่อง cancel:** node ที่ยังเป็น sync จะยกเลิกกลางทางไม่ได้ → I/O node ต้องเป็น async (ใช้ `await asyncio.sleep` ใน mock) เพื่อให้ `CancelledError` เข้าได้ทันที · ตรวจว่ากรณี cancel กลาง turn state ใน checkpoint ไม่ค้างค่า per-turn ที่ทำให้ turn ถัดไปเพี้ยน (`extract_intent` รีเซ็ตฟิลด์ per-turn อยู่แล้ว — ตรวจให้แน่)

**ทดสอบ (G3):**
- [ ] S1: ได้ลำดับ `status → status(fetching) → card → token… → done` และ `card` มาก่อน `token` ตัวแรก
- [ ] S2–S6, glossary, FB-06: ได้ `fallback` แล้ว `done` ไม่มี `token`; `llm_calls` ตรงที่คาด
- [ ] S8: client ปิดหลัง token ตัวที่ 3 → server log `cancelled`, ไม่มี node เดินต่อ, `llm_calls` ไม่เพิ่ม, thread ใช้งานต่อได้ปกติใน turn ถัดไป
- [ ] S9: 5 สตรีมพร้อมกัน event ไม่ปนกัน (ตรวจด้วย `request_id` ในแต่ละ stream) และวัด TTFT (ของ mock) p50/p95
- [ ] ผ่าน relay (ถ้าทำ) event มาทีละชิ้นไม่ถูกรวมก้อน (ดูเวลามาถึงของแต่ละ event)

---

## 7. รายการไฟล์ที่เปลี่ยน

| ไฟล์ | การเปลี่ยน |
|---|---|
| `app/llm.py` | แก้: Protocol async/stream, MockLLM latency + fault, `Call1Result`, `get_llm()` เพิ่มกิ่ง vllm (NotImplemented) |
| `app/templates.py` | **ใหม่:** `template_text()` ย้ายจาก `MockLLM.synthesize` |
| `app/llm_guard.py` | **ใหม่:** `TurnBudget`, `LLMGuard`, `LLMBudgetExceeded` |
| `app/graph.py` | แก้: async nodes, `build_card`, `writer`, ใช้ guard/budget, `chat_stream`, status `upstream_error` |
| `app/events.py` | **ใหม่:** SSE formatting + payload |
| `app/chat_db.py` | เขียนใหม่: async pool + `AsyncPostgresSaver`, ไม่ fallback เงียบ |
| `app/governed_client.py` | **ใหม่:** httpx client → map error |
| `app/main.py` | แก้: lifespan, `/api/chat/stream`, `/healthz`, `/api/chat` ประกอบจาก stream, async reset |
| `app/config.py` | เพิ่ม `GOVERNED_API_URL`, `GOVERNED_MODE`, `LLM_CALL_BUDGET`, `ALLOW_MEMORY_FALLBACK`, `MOCK_*`, `POC_ENABLE_FAULTS` |
| `app/governed_api.py` | **ไม่แก้ logic** |
| `gov_service/*` | **ใหม่ทั้งชุด** (FastAPI จำลอง Go) |
| `contracts/governed_api.openapi.json` | generate |
| `docker-compose.yml` | เพิ่ม `governed-api` |
| `requirements.txt` | pin langgraph/psycopg; เพิ่ม `httpx`, `sse-starlette`, `psycopg-pool` |
| `tests/` | เพิ่ม `test_budget.py`, `test_gov_http.py`, `test_stream.py`, harness รัน scenario → CSV/JSON |
| `static/index.html` | แก้น้อย: โหมด stream |

---

## 8. Test harness และ Definition of Done

**Harness (เล็กที่สุดที่พอ):** สคริปต์ `tests/run_scenarios.py` ยิง S1–S9 (จาก plan §A.3) เข้า `/api/chat/stream` เก็บผลเป็น JSON/CSV: ลำดับ event, `llm_calls`, เวลา TTFT/รวม, จำนวนบริการที่ใช้ — **ไม่ตรวจความถูกต้องของข้อความ/intent แบบเปอร์เซ็นต์** (ตามขอบเขต "เน้น flow")

| Scenario | ต้องเห็น |
|---|---|
| S1 happy path UC-03 | `status→status→card→token…→done`, `llm_calls=2` |
| S2 ขาดพารามิเตอร์ | `fallback` FB-03 ถามครบในข้อความเดียว, `llm_calls=1` |
| S3 กำกวม | FB-02 (≤ 3 ตัวเลือก + "อื่น ๆ") |
| S4 นอกเรื่อง | FB-01 |
| S5 ไม่มีข้อมูล | FB-04 (ใช้ `X-Fault: empty` หรือทะเบียนที่ไม่มี) |
| S6 พลาดซ้ำ 2 | FB-05 + ลิงก์ dashboard |
| S7 JSON พัง/tool error/timeout | ไม่เกิน 2 calls, ลงเส้น FB, ไม่ค้าง |
| S8 client หลุดกลางสตรีม | server ยกเลิก, state ใช้ต่อได้ |
| S9 5 สตรีมพร้อมกัน | ไม่ปน, มีค่า TTFT |

**Definition of Done (G1–G4 + G-API):**
- [ ] `offline_test.py` เดิมผ่านใน `GOVERNED_MODE=inprocess`; harness ใหม่ผ่านใน `http`
- [ ] **Gate "≤ 2 calls"**: S1–S9 ทุกเคส `llm_calls ≤ 2` จากตัวนับกลาง + test ที่พิสูจน์ว่าตัวนับจับ call ที่ 3 ได้
- [ ] **Gate "SSE ครบสาย"**: ครบ 6 event type ตาม contract; S8 ยกเลิกได้
- [ ] **Gate "ครบ FB-01..05"**: ผ่านเส้นทาง SSE และ JSON
- [ ] **Gate "ในเครื่อง ไม่ส่งข้อมูลออก"**: ตั้ง `LANGSMITH_TRACING=false`; รันแล้วไม่มี connection ขาออกนอกเครื่อง (ตรวจด้วยการบล็อกเครือข่ายขาออก/เฝ้า connection ระหว่างรัน harness)
- [ ] Postgres: fail-fast ทำงาน, 5 concurrent ไม่ต่อคิว, restart แล้วกู้ state ได้
- [ ] `contracts/governed_api.openapi.json` สร้างแล้ว พร้อมแจ้ง Go owner
- [ ] ตารางผลดิบ (CSV/JSON) เก็บไว้เป็นหลักฐานเข้ารายงาน D1

---

## 9. ข้อที่ยังไม่ยืนยัน / ต้องถามหรือทดสอบ

1. **Go owner:** path/auth/header/รูป error ของ Governed API จริงเป็นแบบไหน (ร่างใน §2.2 เป็นข้อเสนอ) และ **Pydantic ฝั่งไหนเป็นผู้ตรวจ** (slide เขียน Pydantic แต่ API อยู่ใน Go)
2. **`TurnBudget` ผ่าน `config["configurable"]`:** LangGraph ส่ง object ถึง node ได้ไหม และไม่ถูกบันทึกลง checkpoint metadata — ถ้าไม่ได้ใช้ `ContextVar` (ทดสอบตั้งแต่ G2)
3. **เวอร์ชัน langgraph ที่ pin:** รองรับพารามิเตอร์ `writer` ใน node และ `stream_mode=["custom","updates"]` ตามที่ใช้ — เช็กก่อนเริ่ม G3
4. **Windows + psycopg async:** ต้องใช้ `SelectorEventLoop` (ดู §5.1) — ทดสอบก่อนลงมือ G4 เต็ม ๆ
5. **Cancel กลาง turn:** ผลต่อ checkpoint/ฟิลด์ per-turn — ตรวจใน S8
6. **call 1 พัง → FB-02** เป็นข้อตกลงชั่วคราว ให้ทีมยืนยัน
7. **Audit log เก็บ parameter ดิบหรือ hash** — ถาม P5/PDPA
8. หลาย tool ต่อ turn (รถ + คนขับ) **ไม่อยู่ในแผนนี้** — อยู่ใน backlog ที่ D-L3-11 (แต่ contract `POST /tools/{tool}` ที่ออกแบบนี้รองรับ composite tool ฝั่ง Go ได้โดยไม่ต้องเปลี่ยนโครง)
9. ประมาณงาน ~4 วันเป็นการประเมินจากการอ่านโค้ด ไม่ใช่ค่าที่วัดได้

## 10. ลำดับ commit ที่แนะนำ

1. `chore: pin deps + branch baseline`
2. `feat(gov): FastAPI governed service + client + OpenAPI contract` (+ test HTTP)
3. `refactor(llm): async interface, templates, mock latency/faults`
4. `feat(llm): TurnBudget/LLMGuard + failure rules + tests`
5. `feat(db): AsyncPostgresSaver + pool + healthz, no silent fallback`
6. `feat(stream): build_card, async nodes, SSE endpoint, events`
7. `test: scenario harness S1–S9 + results`

> แต่ละ commit รัน `offline_test.py` ก่อนเสมอ และ commit 2–6 แต่ละอันต้องรัน harness ที่เกี่ยวข้องได้ด้วยตัวเอง

---

## 11. คำถามที่รอตัดสินใจ (Open Questions) — จากการลงมือเขียนโค้ดรอบแรก

> รอบนี้เขียนโค้ดตามแผนบน branch `feat/poc-after-proposal` **โดยไม่ได้รัน/ไม่ได้ commit อะไรเลย** (ยังไม่เคยรันทดสอบสักไฟล์) — จุดที่แผนไม่ชัดถูก **ข้ามหรือทำแบบ placeholder ที่ระบุไว้** และรวบรวมไว้ที่นี่ให้ตัดสินใจ

### A. ข้ามไว้ (ยังไม่ได้ implement เพราะแผนไม่ได้ตัดสิน)

| # | เรื่อง | สถานะในโค้ด | ต้องตัดสินใจ |
|---|---|---|---|
| Q1 ✅ ตัดสินใจแล้ว | **Governed API ล่ม/timeout/5xx (`upstream_error`) ไปที่ fallback ไหน?** ผู้ใช้เลือก (ค): **สร้าง fallback ใหม่ "ระบบล่ม"** | **ทำแล้ว:** `FB-07 System unavailable` (`app/scenarios.py`) + node `fb_unavailable` (`app/graph.py`); `route_after_tool` ส่ง `upstream_error` ตรงเข้า node นี้ **โดยไม่ผ่าน `fallback_gate`** → `fail_count` ไม่ถูกบวกและไม่ถูกรีเซ็ต = **ไม่นับเข้า FB-05** · ไม่เรียก call 2 (`llm_calls=1`) · ข้อความ: "ระบบข้อมูลไม่พร้อมใช้งานในขณะนี้ ไม่ใช่เพราะคำถามของคุณ…" + ปุ่ม "ลองใหม่" (ส่งข้อความเดิมซ้ำ) · ข้อความ error ดิบอยู่ใน trace/log เท่านั้น · S7e/S7f ตรวจ `FB-07` แล้ว | **ยังเหลือให้ยืนยัน 1 ข้อ:** ผู้ใช้ยังไม่ได้บอกเรื่อง "นับเข้า FB-05 หรือไม่" — ผมทำเป็น **ไม่นับ** (ตามที่เสนอ: ระบบล่มไม่ใช่ความผิดผู้ใช้ และ Dashboard ก็ไม่ช่วยถ้าข้อมูลล่ม) ถ้าต้องการให้นับ ให้ส่ง `upstream_error` ผ่าน `fallback_gate` ตามเดิมแล้วเพิ่ม node นี้เข้า `route_fallback` · ข้อความ/ชื่อ FB-07 เป็นร่าง |
| Q2 | **Pin เวอร์ชัน dependency** (Step 0 / §10 commit 1) ต้องรัน `pip show` ซึ่งยังไม่ได้ทำ | `requirements.txt` เพิ่ม `psycopg-pool>=3.2`, `httpx>=0.27`, `sse-starlette>=2.1` แบบ **ไม่ pin**; `langgraph>=0.2` ยังไม่ pin | pin langgraph / langgraph-checkpoint-postgres / psycopg / psycopg-pool หลังเช็กว่ารองรับ `writer: StreamWriter` ใน node, `stream_mode=["custom","updates"]`, `AsyncPostgresSaver` (ดู §9 ข้อ 3) · และยืนยัน Python ≥ 3.11 (README เดิมบอก 3.10+) |
| Q3 | **Fallback เมื่อ call 2 พังกลางสตรีม (มี token ส่งไปแล้ว)** แผนบอกแค่ "ใช้ `template_text` ส่งเป็นข้อความแทน" ไม่ได้บอกว่า client ต้องจัดการข้อความที่มาไม่ครบอย่างไร | ถ้ายังไม่เคยส่ง token → สตรีม template แทน; ถ้าส่งไปแล้วบางส่วน → **ไม่ส่ง token เพิ่ม** (กันข้อความซ้ำ), `reply.text` ใน JSON = template เต็ม, `done.degraded=true` — UI ตอนนี้จึงเห็นข้อความที่ค้างครึ่งเดียวใน SSE mode | เพิ่ม event ให้ client "แทนที่ข้อความ" (เช่น `replace {text}`) หรือให้ client ใช้ `done.degraded` ไปดึงข้อความเต็มเอง หรือยอมรับแบบนี้ |
| Q4 | **`trace` ใน SSE** — แผนไม่ได้บอกว่าต้องส่ง trace ไปกับ stream | `done` มีแค่ `trace_id, llm_calls, fail_count, degraded`; UI โหมด stream จึง **ไม่มีแผง 🔎 trace** (โหมดปิด checkbox stream ยังมี) | อยากให้ `done` พก trace (เฉพาะ dev) หรือไม่ |
| Q5 | **audit log เก็บ parameter ดิบหรือ hash** (§9 ข้อ 7 ถาม P5/PDPA) | ทำเป็น **hash** (`sha256[:16]`) ตามที่แผนเสนอเป็นค่าเริ่มต้น | ยืนยันกับ P5/PDPA |
| Q6 | **ค่าตัวเลขที่แผนไม่ได้กำหนด** (timeout ของ LLM) | ตั้งไว้เองเป็น `LLM_CALL1_TIMEOUT_S=10` (ทั้ง call 1), `LLM_CALL2_TIMEOUT_S=10` (**ต่อ chunk** ของ call 2) ใน `app/config.py` (ปรับด้วย env) — ค่าที่แผนกำหนดแล้วใช้ตามนั้น: Governed 5s/connect 1s, pool 2–10, recursion 12, mock 300ms/30ms | ยืนยัน/เปลี่ยนค่า (ตอนมี Qwen ค่า call 1 ควรมาจากการวัดจริง) |
| Q7 | **วิธีส่ง fault ไป gov_service จาก chatbot** — แผนระบุแค่ header `X-Fault` ฝั่ง gov_service และ `X-Poc-Fault` ฝั่ง LLM | ผมตั้ง header ใหม่ `X-Poc-Gov-Fault` (ที่ `/api/chat*`) → chatbot ส่งต่อเป็น `X-Fault` (เฉพาะ `POC_ENABLE_FAULTS=1`) เพื่อให้ S5b/S7 ทำได้ | ยอมรับชื่อนี้หรือเปลี่ยน |
| Q8 | **ลักษณะของ `/api/chat` เมื่อ turn ล้มทั้งหมด** (เช่น `STATE_UNAVAILABLE`) และ `done` หลัง `error` | SSE: ส่ง `error` แล้วส่ง `done` (`fail_count: null`) เสมอ; JSON: HTTP 503 `{"error":{code,text}}` | ยืนยัน (หรืออยากให้ SSE จบที่ `error` เฉย ๆ) |
| Q9 | **Docker สำหรับ gov_service** — แผนบอกแค่ "เพิ่ม service `governed-api`" | ใช้ `python:3.12-slim` + mount repo + `pip install` ตอนสตาร์ท (ไม่มี Dockerfile) เพราะเป็นของ dev | อยากได้ Dockerfile จริง/เวอร์ชัน Python อื่นหรือไม่ |
| Q10 | ฟิลด์ที่ผมเติมใน contract ที่แผนไม่ได้ระบุ | `card` มี `use_case` เพิ่ม · `fallback.id` ของ glossary = `"glossary"` · `ChatIn.user_id` (ดีฟอลต์ `poc-user`) ส่งเป็น `X-User-Id` · gov_service ตอบ **401 `UNAUTHENTICATED`** เมื่อ token ผิด/ไม่มี `X-User-Role` (และ client ถือเป็น `GovernedUnavailable`) · 422 ของ FastAPI เองกับ 422 `MISSING_PARAMS` ใช้ field `code` แยกกัน | ยืนยัน/คุยกับ Go owner (§9 ข้อ 1) |

### B. ทำตามแผนแล้ว แต่ยัง **ไม่ได้ยืนยันว่าทำงานจริง** (ต้องทดสอบตอนรันครั้งแรก)

1. **`TurnBudget` ผ่าน `config["configurable"]`** (§9 ข้อ 2) — ถ้า LangGraph ไม่ส่ง object ถึง node → `get_budget()` ใน `app/llm_guard.py` จะ raise (ไม่ fail เงียบ); แผนสำรอง `ContextVar` **ยังไม่ได้เขียน**
2. **Windows + psycopg async** (§9 ข้อ 4) — ทำ `run_app.py` ตั้ง `WindowsSelectorEventLoopPolicy` + `chat_db` ตรวจ loop แล้ว fail ชัดเจน; ยังไม่รู้ว่า uvicorn เวอร์ชันที่จะ pin เคารพ policy นี้หรือไม่
3. **node รับ `writer: StreamWriter` / `config: RunnableConfig` เป็นพารามิเตอร์** และ `stream_mode=["custom","updates"]` (§9 ข้อ 3)
4. **Cancel กลาง turn** (§9 ข้อ 5) — `turn_events` ถูก cancel แล้ว `GRAPH.astream` ต้องหยุด; node sync (`fb_*`, `resolve_context`, `fallback_gate`) ยกเลิกกลางทางไม่ได้ (ยกเว้นเป็น async) — เช็กด้วย S8 และดู log `CANCELLED`
5. **call 1 พัง → FB-02** (§9 ข้อ 6) ทำตามแผน (bad JSON: ไม่มี event `error`; timeout/error: มี `error` ไม่ fatal)
6. `fb_*` ที่ยังเป็น sync เรียก `sample_context()`/`examples()` ซึ่งยิง MongoDB ตรง ๆ (ฝั่ง chatbot ยังพึ่ง `app.governed_api.get_mongo_db` ผ่าน `app/scenarios.py`) — ไม่ได้แก้ตามขอบเขตแผน แต่ทำให้ chatbot ยังต่อ Mongo เองอยู่

### B+. ผลการรันครั้งแรก (2026-12-11, Python 3.12.10, langgraph 1.3.2, uvicorn 0.56, Mongo seed จาก `data/generated/`)

ผ่านทั้งหมด: `offline_test`, `test_budget` (A1-A6, B1-B4), `test_stream`, `smoke_test` (27 ข้อ, Postgres จริง), `run_scenarios --faults` (S1-S9 รวม FB-07 และ 5 concurrent stream), fail-fast เมื่อ Postgres ล่ม · ผ่าน 12/13 ข้อใน `test_gov_http`

- ข้อ B.1 `TurnBudget` ผ่าน `config["configurable"]` ✅ · B.3 `writer`/`config` + `stream_mode=["custom","updates"]` ✅ · B.4 cancel ✅ (log `turn CANCELLED (client gone)`, thread ใช้ต่อได้)
- ข้อ B.2 **เจอปัญหาจริงและแก้แล้ว:** uvicorn ≥ 0.36 เลือก loop เอง (ProactorEventLoop บน Windows) จึงไม่เคารพ policy ใน `run_app.py` → แก้เป็น `uvicorn.run(..., loop="none")`
- **บั๊กเดิมที่เจอ (ยังไม่แก้ รอตัดสินใจ):** `driver_ranking` ใน `app/governed_api.py` (`ranked.sort(key=-score)`) ไม่มี tie-break และ `$group` ของ Mongo ไม่รับประกันลำดับ → คนขับที่คะแนนเท่ากัน (D001/D005 ใน 52 วันล่าสุด) สลับอันดับ 1-2 ได้ระหว่างการเรียก ทำให้ `test_gov_http` "HTTP == in-process: driver_ranking" ล้มเป็นครั้งคราว และกระทบ "อันดับ 1 มีปัญหาอะไร" ด้วย · ทางแก้: `key=lambda x: (-x["score"], x["driver_id"])`
- พอร์ต 8000 ในเครื่องผู้ทดสอบถูก Splunk ใช้ → รันแอปด้วย `PORT=8765`

### C. ยังไม่ได้ทำ (นอกขอบเขต "เขียนโค้ดอย่างเดียว" หรือเป็นของ optional)

- Step 0 (`pip show`, เช็ก Python, รัน baseline `offline_test.py`) และการรัน/commit ทั้งหมด
- `contracts/governed_api.openapi.json` — มีสคริปต์ `scripts/export_openapi.py` แล้ว แต่ยังไม่ได้รัน
- `relay` จำลอง Go (§6.3 ข้อ "ไม่บังคับรอบนี้") และการลดขนาด state ที่ checkpoint (§5.1 "ลำดับรอง")
- `VllmLLM` (ตามแผน: `get_llm()` ตั้ง `LLM_PROVIDER=vllm` แล้ว raise `NotImplementedError` พร้อม docstring สัญญา)

## 12. สรุปไฟล์ที่เขียน/แก้รอบนี้ (ยังไม่ commit)

| ไฟล์ | สถานะ |
|---|---|
| `app/llm.py` | แก้: async/stream Protocol, `Call1Result`/`validate_call1`, exceptions, MockLLM latency + fault, `classify()` (rule เดิมไม่แตะ), `get_llm()` + กิ่ง `vllm` |
| `app/templates.py` · `app/llm_guard.py` · `app/events.py` · `app/governed_client.py` | ใหม่ |
| `app/graph.py` | แก้: node async, `build_card`, `writer`, `guard`/`TurnBudget`, `turn_events`/`chat_json`, `startup`/`shutdown` (14 node) — ลบ `chat()` แบบ sync และ `GRAPH` ระดับโมดูล |
| `app/chat_db.py` | เขียนใหม่: `AsyncConnectionPool` + `AsyncPostgresSaver`, fail-fast, `ALLOW_MEMORY_FALLBACK`, `ping`, `delete_thread` async |
| `app/main.py` · `app/config.py` | แก้: lifespan, `/api/chat/stream`, `/healthz`, `/api/chat` ประกอบจาก stream, config ใหม่ |
| `app/governed_api.py` | **ไม่แก้** |
| `gov_service/{__init__,main,schemas,audit,faults}.py` | ใหม่ |
| `run_app.py` · `scripts/export_openapi.py` · `.env.example` | ใหม่ |
| `app/static/index.html` | แก้: โหมด stream (checkbox) |
| `tests/offline_test.py` · `tests/smoke_test.py` | แก้ให้เข้ากับ API async (`classify`, `template_text`, `graph.chat_json`; smoke_test ใช้ `GOVERNED_MODE=inprocess`) |
| `tests/test_budget.py` · `test_gov_http.py` · `test_stream.py` · `run_scenarios.py` | ใหม่ |
| `requirements.txt` · `docker-compose.yml` · `.gitignore` · `README.md` | แก้ |
