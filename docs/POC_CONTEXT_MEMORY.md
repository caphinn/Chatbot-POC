# Person 2 / Track 2 — Implementation Plan: ส่วนที่ควรเพิ่มใน POC จาก R-L7-1 (Postgres checkpoint)

> วันที่ 2026-12-12 · ผู้จัดทำ: may (Person 2) · ที่มา: รายงาน B.1 §R-L7-1 + การตรวจโค้ด `Chatbot-POC` (อ่านอย่างเดียว) + source ของ `langgraph-checkpoint-postgres` 3.3.0
> **ขอบเขต:** (ก) 5 ข้อที่เกี่ยวกับการจัดการ checkpoint ใน Postgres ตาม R-L7-1 (ข้อ 1, 2, 5, 6, 7 — ตามเลขข้อใน backlog เดิม) และ (ข) **เพิ่มเมื่อ 2026-12-12:** ข้อ 8 field ใหม่สำหรับ memory across turns ตาม use case ใน README + ข้อ 9 `messages` + ข้อ 10 lock ต่อ thread (ที่มา R-L7-2/R-L7-6/R-L7-8 ไม่ใช่ R-L7-1; ดู §5) — **ตัดออกจากแผนนี้แล้ว:** ข้อ 3 (pin/freeze เวอร์ชัน) · ข้อ 4 (วัดขนาด/การโตของตาราง) **ย้ายไปเป็น next step หลังต่อ server จริง** (§6) · **ไม่รวม** chat_log (R-L7-7) และการเทียบ mem0/Zep (POC-2 V4/V5)
> **เรื่องที่ยังไม่ตัดสิน:** รวมไว้ที่ทะเบียนใน §8.0 (DEC-01..20) ทุกเรื่องมี placeholder ✱ ให้ใช้ทำงานต่อไปก่อน ไม่ใช่ข้อสรุป
> **สถานะหลักฐาน:** `[code]` ตรวจจากโค้ดของ POC · `[lib]` ตรวจจาก source ของไลบรารีเวอร์ชัน 3.3.0 แต่ **ยังไม่ได้รันกับ POC จริง** · `[proposal]` ข้อเสนอของผม · `[est]` ประมาณการ ไม่ใช่ค่าที่วัด
> **หลักการ POC:** เน้นดู flow/กลไก ไม่ทดสอบความแม่นของ LLM (mock LLM ยังใช้อยู่) · การวัด resource (VRAM/latency/ขนาด DB) **ไม่ทำในรอบนี้** จะทำเมื่อต่อ server จริงแล้ว ตาม §6

---

## 0. สรุป

| # | งาน | ที่มาใน R-L7-1 | ไฟล์หลักที่แตะ | ขนาด `[est]` | ลำดับ |
|---|---|---|---|---|---|
| 2 | เปลี่ยน `delete_thread` ไปเรียกของ saver + ให้ reset รายงานความล้มเหลว | อย่า DELETE ตรง; ใช้ method ของ saver | `app/chat_db.py`, `app/graph.py`, `app/main.py` | 0.25 วัน | Phase 1 |
| 1 | prune job (`keep_latest` / `delete`) | ไม่มี TTL ในตัว; checkpoint สะสม | `app/chat_db.py`, `scripts/prune_checkpoints.py` (ใหม่), `app/config.py` | 1 วัน | Phase 1 |
| 6 | เทสต์ว่า prune ไม่ทำให้ thread ที่ active พัง | ข้อสรุปของ R-L7-1 | `tests/test_prune.py` (ใหม่) | 1 วัน | Phase 1 |
| 7 | ผูก `thread_id` กับผู้ใช้ + ตรวจรูปแบบ id | D-L7-6; docs: ≤ 255 ตัวอักษร ใช้ UUID | `app/chat_db.py`, `app/main.py`, `app/static/index.html`, `tests/test_thread_owner.py` (ใหม่) | 1 วัน | Phase 2 (ขนานได้) |
| 5 | ลดขนาด state ที่ checkpoint (gap G6) | blobs โตตามค่า channel ขนาดใหญ่ | `app/graph.py` (+ `app/main.py`) | P1 0.5 วัน · P2 1.5–2 วัน | Phase 3 (ทีมตัดสินว่าจะทำหรือข้าม) |
| 8 | field ใหม่ใน `ChatState` สำหรับ memory across turns (`last_tool`, `last_plate`, `last_driver`, `last_time` ขยาย, `last_event_type`, `pending_tool`, `slots_role`) + กฎสืบทอด/ล้าง slot + guard role | UC-01..05, FB-03 ใน README; taxonomy T1–T8 (R-L7-6) | `app/graph.py`, `app/followup.py` (ใหม่), `app/llm.py`, `tests/test_memory.py` (ใหม่) | ≈ 3.75 วัน | Phase 4 |
| 9 | `messages` (user + คำตอบสุดท้าย, ตัดตอนเขียน, เพดานความยาวต่อข้อความ) + node `remember` | R-L7-2, R-L7-8 | `app/graph.py`, `app/memory.py` (ใหม่), `app/config.py` | ≈ 2.25 วัน | Phase 4 |
| 10 | lock ต่อ thread กันสอง request ชนกัน (ตอบ 409 `THREAD_BUSY`) | R-L7-8 §8.2 (singleton/lock) — ที่ตรวจพบ: POC ไม่มี lock ต่อ thread | `app/main.py`, `app/graph.py` (หรือ `app/thread_lock.py`), `tests/test_memory.py` | ≈ 0.5 วัน | Phase 4 |
| 11 | **(เลื่อน — next step)** POC วัด resource บน server จริง: prompt token, VRAM/KV cache, latency, เวลา checkpoint, ขนาด/การโตของ Postgres, connection pool, CPU/RAM, soak | D2 ใน meeting note (latency, VRAM); B.1 §3.2–3.3 | `scripts/resource_poc.py` (ใหม่) + timer ที่เปิดด้วย env | ≈ 3–4 วัน (ไม่รวมในยอดรวม) | หลังต่อ server จริง (§6) |

รวมประมาณ **10.75–12.25 วันทำงาน `[est]`** (ข้อ 1, 2, 5, 6, 7 = 4.25–5.75 วัน + ข้อ 8, 9, 10 ≈ 6.5 วัน; **ไม่รวมข้อ 11**; ประเมินจากการอ่านโค้ด ไม่ใช่ค่าที่วัด)

**ลำดับ:** ทำให้ลบได้ถูกวิธีและมี prune พร้อมเทสต์ (Phase 1) → ผูกเจ้าของ thread (Phase 2) → ตัดสินเรื่องลดขนาด state (Phase 3) → field ใหม่ `messages` และ lock ต่อ thread (Phase 4 — เริ่มขนานกับ Phase 1–2 ได้ แต่เทสต์ M13 ต้องรอ prune ของข้อ 1; ถ้า Phase 3 เลือก P2 ต้องให้ node `remember` อ่านจาก scratch) → **(เลื่อน)** POC วัด resource บน server จริง (§6)

---

## 1. สถานะปัจจุบันของ POC (ตรวจจากโค้ด)

- `[code]` `app/chat_db.py`: `AsyncConnectionPool` ตัวเดียว (`autocommit=True`, `row_factory=dict_row`, `prepare_threshold=0`) + `AsyncPostgresSaver(pool).setup()` ครั้งเดียวตอน startup; Postgres ไม่พร้อม → process ไม่ขึ้น (เว้น `ALLOW_MEMORY_FALLBACK=1`)
- `[code]` `chat_db.delete_thread` (บรรทัด 90–100) ลบด้วย `DELETE FROM` ตรง 3 ตาราง (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`); backend แบบ memory เรียก `_saver.delete_thread`
- `[code]` `graph.reset` ครอบ `try/except` แล้วแค่ `logger.warning` และ `POST /api/reset` ตอบ `{"ok": true}` เสมอ → ลบล้มเหลวแล้วผู้ใช้ไม่รู้
- `[code]` `main.py`: `ChatIn.thread_id: str` ไม่ตรวจรูปแบบ; `user_id` มาจาก request body (DEV AUTH SIMULATOR, default `"poc-user"`) ไม่มีการตรวจเจ้าของ thread; `/api/reset` รับแค่ `thread_id`
- `[code]` `app/static/index.html`: `tid = crypto.randomUUID()` (UUID อยู่แล้ว); ปุ่ม reset เรียก `/api/reset` แล้วสร้าง UUID ใหม่; request ไม่ได้ส่ง `user_id` (ใช้ default ทุกครั้ง)
- `[code]` `requirements.txt`: `langgraph>=0.2`, `langgraph-checkpoint-postgres>=3.2`, `psycopg[binary]>=3.2`, `psycopg-pool>=3.2` 
- `[code]` `graph.turn_events` อ่านผลสุดท้ายด้วย `GRAPH.aget_state(...)` (`reply`, `trace`, `fail_count`, `status`) และใน `updates` ใช้ `upd["reply"]` ของ node ใน `FALLBACK_NODES` ส่ง event `fallback`
- `[code]` ไม่มี prune job, ไม่มีตารางผูกเจ้าของ thread
- `[code]` memory ข้าม turn มีแค่ `fail_count`, `last_ranking`, `last_time` (สองตัวหลังเขียนเฉพาะหลัง `driver_ranking`); ไม่มี `messages`; `fb_missing` ไม่จำ tool ที่รอ; `resolve_context` ไม่เช็ค role กับ `last_ranking` (รายละเอียด §5.1)
- `[lib]` `AsyncPostgresSaver` 3.3.0 มี `aprune(thread_ids, *, strategy="keep_latest")` (strategy `keep_latest` / `delete`) และ `adelete_thread`

---

## 2. Phase 1 — ลบ/ตัดอย่างถูกวิธี

### ข้อ 2: `delete_thread` ใช้ method ของ saver

- [ ] `chat_db.delete_thread`: backend postgres เรียก `await _saver.adelete_thread(thread_id)` แทน `DELETE` ตรง (backend memory ยังเรียก `_saver.delete_thread` เหมือนเดิม)
- [ ] ให้ `graph.reset` **ไม่กลืน error**: ล้มเหลว → ส่งต่อ exception; `POST /api/reset` ตอบ 500 `{"ok": false, "error": {...}}` (ผู้ใช้/เจ้าของ UI ต้องรู้ว่าลบไม่สำเร็จ — เกี่ยวกับ PDPA)
- [ ] `tests`: สร้าง thread A (2 turn) + thread B (1 turn) → reset A → นับแถวของ A ใน 3 ตาราง = 0 และของ B ไม่เปลี่ยน → turn ใหม่บน A เริ่มจาก state ว่าง (`fail_count` กลับเป็น 0)
- **DoD:** reset ลบครบทั้ง 3 ตาราง ผ่านทางของ saver; ความล้มเหลวมองเห็นได้; B ไม่ถูกกระทบ
- **ข้อควรระวัง `[lib]`:** ยืนยันว่า `adelete_thread` ลบตารางเดียวกับของเดิมบนเวอร์ชันที่ติดตั้งอยู่ (ผมอ่านจาก source 3.3.0 แต่ยังไม่ได้รัน)

### ข้อ 1: prune job

**นโยบาย `[proposal]`** (ตัวเลขเวลาเป็นพารามิเตอร์ ไม่ตั้งค่าเอง — ต้องให้ SCGJWD/DPO กำหนด):

| นโยบาย | ใช้กับ | วิธี |
|---|---|---|
| **compact** | thread ที่ไม่มีกิจกรรมนานกว่า `PRUNE_COMPACT_AFTER_H` | `aprune(..., strategy="keep_latest")` → เหลือ state ล่าสุดของ thread (แชตต่อได้ ประวัติ snapshot ย้อนหลังหาย) |
| **expire** | thread ที่ไม่มีกิจกรรมนานกว่า `RETENTION_DAYS` | `aprune(..., strategy="delete")` (+ ลบแถวใน `thread_owner` ตามข้อ 7) |

- [ ] `app/config.py`: เพิ่ม `PRUNE_COMPACT_AFTER_H` และ `RETENTION_DAYS` — **ค่าเริ่มต้น = ปิด (None)** จนกว่าจะมีการกำหนด; log WARN ตอน startup ถ้า retention ไม่ได้ตั้ง
- [ ] `chat_db.py`: เพิ่ม
  - `list_idle_threads(older_than)` — หา thread ที่กิจกรรมล่าสุดเก่ากว่ากำหนด โดยใช้ `max((checkpoint->>'ts')::timestamptz)` จากตาราง `checkpoints` (ฟิลด์ `ts` อยู่ใน JSON ของ checkpoint `[lib]`; **ต้องทดสอบการ cast**)
  - `prune_threads(thread_ids, strategy)` — ครอบ `aprune`, ส่ง `thread_ids` เป็น list (ส่ง string เดี่ยวจะ `TypeError`), จับ `SerializationFailure` / `DeadlockDetected` แล้วลองใหม่ 1 ครั้ง `[lib]`
- [ ] `scripts/prune_checkpoints.py`: CLI เรียก `list_idle_threads` → `prune_threads`; **ค่าเริ่มต้นเป็น dry-run** (พิมพ์รายการ thread และจำนวนแถวที่จะลบ) ต้องใส่ `--apply` ถึงจะลบจริง; รันได้ครั้งละหนึ่งตัวเท่านั้น (กัน prune ซ้อน) — บน Windows ตั้ง `WindowsSelectorEventLoopPolicy` เหมือน `run_app.py`
- [ ] ตั้งเวลารัน (cron/Task Scheduler) **อยู่นอกขอบเขตโค้ด POC** — ระบุในเอกสารว่าต้องมีตัวเรียก
- **DoD:** dry-run แสดงผลถูกต้อง; `--apply` ลดแถวตามที่ dry-run บอก; ไม่แตะ thread ที่ยัง active; รันซ้ำไม่ error
- **ข้อควรระวัง `[lib]`:** `keep_latest` ไม่ปลอดภัยถ้ามีการ fork/replay จาก checkpoint ที่กำลังถูกลบ (POC ไม่ใช้) และ prune เสียประวัติ snapshot ที่ time-travel/debug ใช้ — ข้อมูลที่ตรวจสอบย้อนหลังได้ต้องไปอยู่ใน chat_log (นอกขอบเขตแผนนี้)

### ข้อ 6: เทสต์ prune

`tests/test_prune.py` (รูปแบบเดียวกับเทสต์เดิม: สคริปต์เดี่ยว + `check(name, cond)`; ต้องมี Postgres จาก `docker-compose`) — ถ้าไม่มี Mongo ใช้ `GRAPH.aupdate_state(...)` ใส่ `last_ranking`/`last_time` โดยตรง (**ต้องยืนยันว่าใช้ได้กับ graph นี้**)

| ID | สถานการณ์ | ต้องเห็น |
|---|---|---|
| P1 | thread มี ≥ 3 turn แล้ว `keep_latest` | แถว `checkpoints` ของ thread เหลือ 1; ไม่มี blob ที่ไม่มี checkpoint อ้างถึง; `fail_count`/`last_ranking`/`last_time` ยังอยู่ |
| P2 | หลัง P1 ส่ง turn ใหม่บน thread เดิม | ทำงานปกติ; `resolve_context` ยัง resolve "อันดับ 1" ได้จากค่าเดิม |
| P3 | prune ขณะ turn บน thread เดียวกันกำลังรัน (ใช้ `MOCK_CALL1_MS` ให้ turn นานพอ) | turn จบด้วยคำตอบถูก ไม่มี exception ที่ไม่ได้จัดการ; state หลังจบสอดคล้อง `[lib: เอกสารระบุว่าปลอดภัยกรณีมี run เพิ่มข้อมูลระหว่างนั้น]` |
| P4 | prune thread A ขณะ thread B มีข้อมูล | แถวของ B ไม่เปลี่ยน |
| P5 | `strategy="delete"` | A เหลือ 0 แถวใน 3 ตาราง; turn ใหม่เริ่มจาก state ว่าง |
| P6 | prune ซ้ำสองครั้งติดกัน | ไม่ error, ผลเท่าเดิม |
| P7 | ส่ง `thread_ids` เป็น string เดี่ยว / list ว่าง | `TypeError` / ไม่ทำอะไร (ยืนยันพฤติกรรมของไลบรารี) |

- **DoD:** P1–P6 ผ่านบน Postgres จริง; P3 ผ่านซ้ำ ≥ 10 รอบ (กันผลบังเอิญ)

---

## 3. Phase 2 — ผูกเจ้าของ thread (ข้อ 7)

**ปัญหาปัจจุบัน `[code]`:** ใครรู้ `thread_id` ก็คุย/reset ได้ และความผูกพันกับผู้ใช้อยู่แค่ใน `checkpoints.metadata` (JSONB) ซึ่งไม่ใช่ที่เก็บความเป็นเจ้าของที่เชื่อถือได้

**ออกแบบ `[proposal]`:** ตารางของเราเอง (ไม่ใช่ของ LangGraph) สร้างด้วย `CREATE TABLE IF NOT EXISTS` ตอน startup ถัดจาก `setup()`

| คอลัมน์ | ชนิด | ความหมาย |
|---|---|---|
| `thread_id` (PK) | TEXT | id ของ thread (UUID ไม่เกิน 255 ตัวอักษร) |
| `user_id` | TEXT NOT NULL | เจ้าของ |
| `created_at` | TIMESTAMPTZ default now() | |
| `last_seen_at` | TIMESTAMPTZ | อัปเดตทุก turn (ใช้ช่วยหา thread ที่ idle) |

- [ ] `chat_db.py`: `ensure_thread(thread_id, user_id)` → `INSERT ... ON CONFLICT DO NOTHING` แล้วอ่านเจ้าของ; ถ้าไม่ใช่ผู้เรียก → `ThreadForbidden`
- [ ] `main.py`: ตรวจ `thread_id` เป็นรูปแบบ UUID และยาว ≤ 255 (ผิด → 422); เรียก `ensure_thread` ก่อนเข้า graph ทั้ง `/api/chat`, `/api/chat/stream`, `/api/reset` (เจ้าของไม่ตรง → 403 `THREAD_FORBIDDEN`, **ไม่แตะ graph/checkpoint**); `/api/reset` ต้องรับ `user_id` ด้วย
- [ ] `delete`-policy (ข้อ 1/2) ลบแถว `thread_owner` ของ thread ที่ถูกลบ; `keep_latest` ไม่ลบ
- [ ] `index.html`: ตัวเลือก user ใน UI (เช่น `poc-user`, `poc-user-2`) และส่ง `user_id` ทุก request — เพื่อทดสอบด้วยมือได้ (ปัจจุบัน UI ไม่ส่ง `user_id`)
- [ ] เอกสารกำกับว่านี่คือ **ตัวจำลอง**: ใน production ตัวตนมาจาก JWT ที่ Go backend ตรวจ และ **ยังไม่ได้ตัดสินว่าใครออก `thread_id`** (ดูข้อ 6 ของ §8)
- **เทสต์ `tests/test_thread_owner.py`:**
  - ผู้ใช้ A สร้าง thread แล้ว B เรียก chat/stream/reset ด้วย id เดียวกัน → 403 และไม่มีแถวใหม่ใน checkpoint จากการเรียกของ B
  - A ส่ง turn ที่สองได้ปกติ (state ต่อเนื่อง)
  - `thread_id` ไม่ใช่ UUID / ยาวเกิน 255 → 422
  - เรียกพร้อมกัน 2 ผู้ใช้ด้วย thread ใหม่ id เดียวกัน → มีผู้ชนะเพียงคนเดียว
- **DoD:** เทสต์ทั้งหมดผ่าน; ไม่มีเส้นทางเข้า graph ที่ข้ามการตรวจเจ้าของ
- **หมายเหตุ PDPA:** `user_id` ยังคงอยู่ใน `checkpoints.metadata` ทุก snapshot (LangGraph คัดลอกค่า string จาก `config.configurable` อัตโนมัติ) — การลบ thread ต้องครอบทั้งตารางนี้และ `thread_owner`

---

## 4. Phase 3 — ลดขนาด state ที่ checkpoint (ข้อ 5, gap G6)

**ปัญหา `[code]`:** `result` (Governed API จำกัดที่ `MAX_LIMIT = 20` แถวต่อคำขอ), `reply` (การ์ด) และ `trace` อยู่ใน state ทุก step จึงถูกเขียนเป็น blob ใหม่ทุก turn (เวอร์ชันใหม่ของ channel ที่เปลี่ยนทุก turn) และ `turn_events` พึ่ง `aget_state` อ่าน `reply`/`trace` กลับ จึง **ลบ field ออกอย่างเดียวไม่ได้**

**การตัดสินใจ:** ตอนนี้ยังไม่มีตัวเลขขนาดรองรับ — ทีมเลือกว่าจะทำข้อ 5 หรือข้าม (ข้ามแล้วใช้ prune ตามข้อ 1 อย่างเดียว) โดยอาศัยเหตุผลเชิงโครงสร้างด้านบน หรือรอผล R5 ของ POC วัด resource (§6) แล้วค่อยตัดสิน

| ทางเลือก | แนวคิด | ผลต่อขนาด | ต้นทุน/ความเสี่ยง |
|---|---|---|---|
| **P1: `finalize` node + prune** `[proposal]` | เพิ่ม node สุดท้ายก่อน END ที่ตั้ง `result`/`reply`/`trace`/`detail` เป็นค่าว่าง **หลังจากที่ผลถูกส่งออกแล้ว** (ดึงผลจาก `updates` stream แทนการอ่าน `aget_state` ท้าย turn) แล้ว `keep_latest` เป็นระยะ | snapshot **ล่าสุด**เล็ก (โหลดเร็ว) แต่ snapshot ระหว่าง turn ยังมี blob ใหญ่จนกว่าจะ prune → ไม่ลดปริมาณที่เขียน | แก้ `turn_events` ให้เก็บ `reply`/`trace` จาก `updates`; `fail_count` ที่ไม่มี node เขียนใน turn นั้นยังต้องอ่านจาก state |
| **P2: scratch ต่อ request** `[proposal]` | เก็บ `result`/`reply`/`trace`/`detail` ในวัตถุชั่วคราวที่ส่งผ่าน `config["configurable"]` (แบบเดียวกับ `TurnBudget` ที่ POC ใช้อยู่แล้ว) ไม่ใส่ใน state | blob ใหญ่ **ไม่ถูกเขียนเลย** | แก้หลาย node (`_t(state, …)`, `fb_*`, `synthesize` ที่อ่าน `state["result"]`/`state["reply"]`/`state["detail"]`) และ event `fallback` ที่ดึงจาก `upd["reply"]`; เสียความสามารถ resume กลางทางของข้อมูลชั่วคราว (ซึ่ง POC ไม่ได้ใช้) |

- [ ] ตัดสินเลือก P1 / P2 / ข้าม
- [ ] ถ้าทำ: เกณฑ์ผ่านคือ ชุดเทสต์เดิมผ่านทั้งหมด (`offline_test.py`, `test_budget.py`, `test_stream.py`, `run_scenarios.py` S1–S9), ลำดับ event และ `reply`/`trace` ใน JSON/SSE เหมือนเดิม
- **DoD (ถ้าทำ):** เทสต์เดิมผ่านครบ และ field ที่ตัดออกไม่อยู่ใน state ที่ checkpoint (ตรวจจาก `aget_state` หลังจบ turn)
- **เชื่อมกับข้อ 9:** node `remember` ต้องอ่าน `reply.text` ก่อนที่ finalize (P1) จะล้าง หรือจาก scratch (P2)

---

## 5. Phase 4 — Memory across turns: field ใหม่ใน `ChatState` + `messages` + lock ต่อ thread (ข้อ 8–10)

> **ที่มา:** use case UC-01..05 และ fallback FB-01..07 ใน `README.md` ของ POC · follow-up taxonomy T1–T8 ในรายงาน B.1 (R-L7-6) · ผลทดลอง `MockLLM.classify` และการอ่านโค้ด `graph.py` (read-only) เมื่อ 2026-12-12 · รูปแบบ `messages` อ้าง R-L7-2 และ R-L7-8
> **ขอบเขตที่ขยาย:** เวอร์ชันก่อนหน้าของแผนนี้ตัด slot ใหม่และ `messages` ออก (ไปไว้ที่ POC-2) — ส่วนนี้เพิ่มเข้ามาตามคำขอ แต่ **ยังเป็นข้อเสนอ** หลายจุดต้องให้ทีมตัดสินใจ (§5.9)
> **หลักการ:** ไม่เพิ่ม LLM call (เพดาน ≤ 2 calls/turn) · กฎสืบทอด slot เป็น **rule-based ในโค้ด** (D-L7-4) ไม่ให้โมเดลตัดสินเอง · เก็บเฉพาะตัวอ้างอิง ไม่เก็บ payload ที่ผ่านสิทธิ์ (D-L7-6)

### 5.1 สถานะปัจจุบัน `[code]`

| ประเด็น | ที่พบ |
|---|---|
| ที่เขียน memory | `build_card` เขียน `last_ranking` และ `last_time` **เฉพาะเมื่อ tool = `driver_ranking`**; `fail_count` เขียนโดย `fallback_gate` (+1) และถูก reset โดย `build_card`/`glossary`/`fb_defer` — **UC-01/02/03/05 ไม่ทิ้งอะไรไว้ให้ turn ถัดไปเลย** |
| ที่อ่าน memory | `resolve_context` ใช้ `last_ranking`/`last_time` เมื่อมี `_rank_ref` ("อันดับ N") เท่านั้น |
| FB-03 | `fb_missing` ถามพารามิเตอร์ที่ขาด แต่ **ไม่จำว่ากำลังรอ tool ไหน** → คำตอบสั้น ๆ ของผู้ใช้ (เช่น ทะเบียนอย่างเดียว) ถูกมองเป็น OOD (ดู 5.2) |
| call 1 | `ctx` ที่ส่งเข้า call 1 มี `last_ranking` กับ `fault` เท่านั้น และ `MockLLM.classify` **ไม่อ่าน `ctx`** |
| Role | `resolve_context` ใช้ `last_ranking` โดยไม่เช็คว่า role ตอนนี้ยังมีสิทธิ์จัดอันดับ (manager เท่านั้น) หรือไม่ |
| ประวัติข้อความ | ไม่มี `messages` ใน state |

**ผลทดลองกับ `MockLLM.classify` จริง (read-only, 2026-12-12):** "1กข-1234" → ไม่เลือก tool และ `parameters` ว่าง · "แล้วเมื่อวานล่ะ" → ไม่เลือก tool · "คันเดิม มีประวัติเตือนไหม" → `warning_history` แต่ `parameters` ว่าง (ไม่มีทะเบียนให้) · "ไม่ใช่ ทะเบียน 2กข-5678" → `ambiguous` — ทั้งหมดเป็นผลของ mock แบบ regex ถ้าเป็น Qwen อาจต่างออกไป แต่สาเหตุเชิงโครงสร้าง (state ไม่มีข้อมูลให้ใช้) เหมือนกัน

### 5.2 ข้อ 8 — field ใหม่ใน `ChatState` (memory across turns)

| field | ชนิด | เขียนโดย | อ่านโดย | ใช้กับ | อายุ/การล้าง |
|---|---|---|---|---|---|
| `last_tool` | str / None | `build_card` ทุก tool ที่สำเร็จ | กฎ R2, R3 | UC-01..05 · T2, T4, T6 | ถูกเขียนทับเมื่อสำเร็จครั้งถัดไป; fallback/glossary/no_such_data **ไม่ล้าง** |
| `last_plate` | str / None | `build_card` จากพารามิเตอร์ที่ resolve แล้ว (`license_plate`) | `resolve_context` | UC-01/02/03/05 · T1, T4, T6 | เขียนทับเมื่อมี entity ใหม่ที่ระบุชัด; **ล้างหลัง `driver_ranking`** (R6) |
| `last_driver` | str / None | `build_card` จาก `driver_name` ที่ resolve แล้ว (รวมที่ได้จาก "อันดับ N") | `resolve_context` | UC-01/02/03/05 · T1, T4, T6 | เหมือน `last_plate` |
| `last_time` | str / None | **ขยาย:** `build_card` ทุก tool ที่มี `relative_time` (ปัจจุบันเขียนเฉพาะ ranking) | `resolve_context` | ทุก UC · T2, T4 | เขียนทับเมื่อสำเร็จครั้งถัดไป |
| `last_event_type` | str / None | `build_card` (ตั้งเมื่อ tool = `event_log` และมี `event_type`; ล้างเป็น None เมื่อ tool อื่นสำเร็จ) | กฎ R2 | UC-03 · T2 | ตาม `last_tool` |
| `pending_tool` | dict / None — `{tool, params, missing}` | `fb_missing` | `extract_intent` (R5) | FB-03 · T5 | ล้างเมื่อ tool นั้นสำเร็จ หรือ turn ถัดไปไม่เติม field ที่ขาดเลย (ต้องตัดสิน §5.9 ข้อ b) |
| `slots_role` | str / None | `build_card` (role ตอนเขียน `last_ranking`) | `resolve_context` | D-L7-6 | คู่กับ `last_ranking` |

**คงเดิม:** `last_ranking`, `fail_count` · **ยังไม่เพิ่ม (ให้ตัดสินทีหลัง):** `last_fail_topic` (T8 — FB-05 ตอนนี้นับ fallback ติดกันทุกเรื่อง ยังไม่มีหลักฐานว่าสร้างปัญหา), `last_limit` ของ ranking (ผลต่อ UX เล็กน้อย) · **ไม่เก็บ:** ผลดิบ (`result`), การ์ด, trace — ตามหลัก "เก็บเฉพาะตัวอ้างอิง"

**ตัวอย่างการเขียน slot** (จาก UC ใน README):

| turn | ผู้ใช้ | slots หลังจบ turn |
|---|---|---|
| 1 | "รายงาน risk score ของทะเบียน 9ชอ-9928 ใน 52 วันล่าสุด" (UC-01) | `last_tool=risk_score`, `last_plate=9ชอ-9928`, `last_time=52 วันล่าสุด` |
| 2 | "แล้วประวัติเตือนของคันเดิมล่ะ" (T1, T4) | `last_tool=warning_history`, `last_plate` คงเดิม, `last_time` คงเดิม |
| 3 | "ทะเบียน 9ชอ-9928 ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา" (UC-03) | `last_tool=event_log`, `last_event_type=SPEEDING`, `last_time=7 วันที่ผ่านมา` |
| 4 | "แล้ว 30 วันล่ะ" (T2) | ใช้ `event_log` + ทะเบียนเดิม + `SPEEDING` + เวลาใหม่ |
| 5 | "คนขับ 5 อันดับที่มีความเสี่ยงสูงสุดใน 52 วันล่าสุด" (UC-04) | `last_ranking` ถูกเขียน, `last_plate`/`last_driver` ถูกล้าง |
| 6 | "อันดับ 1 มีปัญหาอะไรบ้าง" (UC-04b) | `last_driver` = คนอันดับ 1, `last_tool=event_log` |

### 5.3 กฎสืบทอด/ล้าง slot (rule-based — ไม่เพิ่ม LLM call)

ตัวตรวจ follow-up เป็นโมดูลใหม่ `app/followup.py` (ฟังก์ชันเดียว `detect(text)` คืน flag: `entity_ref` ("คันเดิม/คนนั้น/คันนี้/คนเดิม"), `topic_omitted` (รูป "แล้ว…ล่ะ"/"ขอย้อนหลัง…" ที่ไม่มีคำบอก tool), `correction` ("ไม่ใช่/หมายถึง/ขอแก้เป็น")) ทำงานใน `extract_intent` **หลัง call 1 และก่อน routing** เพราะถ้าปล่อยให้ `route_after_intent` เห็น tool = None ก่อน จะตกเป็น OOD ไปแล้ว

**ลำดับความสำคัญ:** (1) สิ่งที่ผู้ใช้พิมพ์ชัดในประโยคนี้ชนะเสมอ → (2) ถ้ามี marker จึงสืบทอดจาก slot → (3) ไม่มี marker ไม่สืบทอด (ตก FB-03 ตามเดิม) — ค่าเริ่มต้นแบบอนุรักษ์เพื่อกันการสืบทอดผิดคัน (T7) · **ถ้า LLM ที่อ่าน `history` กับ slot ได้ entity ต่างกัน ให้ slot ชนะและบันทึกความต่างใน `trace`** (DEC-20 — placeholder ยังไม่ตัดสิน)

| กฎ | เงื่อนไข | ผล | ตัวอย่าง |
|---|---|---|---|
| R1 | `entity_ref` + call 1 เลือก tool แล้ว | ใส่ `license_plate`/`driver_name` จาก `last_*`; ไม่ระบุเวลา → ใช้ `last_time` | "ประวัติเตือนของคันเดิม" (T1, T4) |
| R2 | `topic_omitted` + call 1 ไม่เลือก tool | tool = `last_tool`; entity = `last_*`; `event_type` = `last_event_type`; เวลา = ที่ระบุใหม่ | "แล้วเมื่อวานล่ะ", "แล้ว 30 วันล่ะ" (T2) |
| R3 | `correction` + มี entity ใหม่ในประโยค | tool = `last_tool`; เวลา = `last_time`; **แทนที่** entity | "ไม่ใช่ ทะเบียน 2กข-5678" (T6) |
| R4 | `_rank_ref` (เดิม) | เหมือนเดิม + ตรวจ role ตาม §5.4 | "อันดับ 3 มีปัญหาอะไร" (T3) |
| R5 | มี `pending_tool` และ call 1 ดึง field ที่ขาดได้อย่างน้อยหนึ่งตัว | merge เข้า `pending_tool.params`; tool = `pending_tool.tool`; ล้าง pending | ตอบ "1กข-1234" หลัง FB-03 (T5) |
| R6 | tool สำเร็จพร้อม entity ระบุชัด / tool = `driver_ranking` | แทนที่ entity เดิม; ranking → ล้าง `last_plate`/`last_driver` | เปลี่ยนหัวข้อ (T7) |
| R7 | glossary / no_such_data / OOD / ambiguous | **ไม่แตะ slot** | ถาม "risk score คืออะไร" คั่นกลางแล้วถามต่อได้ |

**ข้อจำกัดที่ต้องแก้คู่กัน (R5):** `MockLLM.classify` คืน `parameters` ว่างเมื่อไม่เลือก tool (เช่น "1กข-1234") ทำให้ R5 ไม่มีอะไรให้ merge → ต้องปรับให้ call 1 คืน entity/เวลาที่ดึงได้แม้ tool = None (และตรวจว่า `validate_call1` ยอมรับ) — เป็นการปรับ **สัญญา call 1** ที่ `VllmLLM` ในอนาคตต้องทำตามด้วย

### 5.4 Guard เรื่อง role (D-L7-6)

- เขียน `slots_role` พร้อม `last_ranking`; ใน `resolve_context` ถ้า role ปัจจุบันไม่มีสิทธิ์ `driver_ranking` (เฉพาะ manager) ให้ **ไม่ใช้** `last_ranking` และถือเป็น unresolved (ใช้ข้อความ FB-03 เดิม "ยังไม่มี leaderboard ในบทสนทนานี้")
- เหตุผล: ปัจจุบัน `viewer` ที่เข้ามาใน thread ที่ manager เคยจัดอันดับไว้ จะแปลง "อันดับ 1" เป็นชื่อคนขับได้ ซึ่งเป็นข้อมูลที่ `viewer` ไม่มีสิทธิ์เห็นผ่าน tool จัดอันดับ — **ความเสี่ยงใน POC ต่ำ** (role มาจาก dev simulator และข้อ 7 ผูก thread กับ user) แต่เป็นหลักการที่ควรมีก่อนต่อ JWT จริง
- entity slot (`last_plate`/`last_driver`) ไม่ต้อง guard เพิ่ม เพราะ Governed API เช็ค RBAC ทุกครั้งที่เรียก tool

### 5.5 งานย่อย — ข้อ 8

- [ ] `app/graph.py` — `ChatState`: เพิ่ม field ตาม §5.2
- [ ] `build_card`: เขียน `last_tool/last_plate/last_driver/last_time/last_event_type` ทุก tool ที่สำเร็จ จาก `state["tool_call"]["parameters"]` (ซึ่ง resolve แล้ว); ranking → ล้าง entity slot; ล้าง `pending_tool`; คงโค้ด `last_ranking` เดิมและเพิ่ม `slots_role`
- [ ] `fb_missing`: เขียน `pending_tool = {tool, params (ที่มีแล้ว), missing: fields}` — **ไม่เขียนใน `fb_defer`** (กรณี `fail_count` ≥ 2 ตัด FB-03 ไปเป็น Defer)
- [ ] `app/followup.py` (ใหม่) + เรียกใน `extract_intent` ตามกฎ R2/R3/R5 ก่อน routing; เรียกกฎ R1/R4/R6 ใน `resolve_context`
- [ ] `resolve_context`: เพิ่ม guard ตาม §5.4 และบันทึกใน `trace` ว่าสืบทอดอะไรจาก slot ไหน (เช่น `inherited: {license_plate: last_plate}`) เพื่อให้มองเห็นใน UI trace
- [ ] `app/llm.py`: ปรับ `MockLLM.classify` ให้คืน entity/เวลาที่ดึงได้แม้ tool = None; ตรวจ `validate_call1`; บันทึกสัญญา call 1 ใหม่ในเอกสารของ `LLMClient` (ใช้เมื่อเขียน `VllmLLM`)
- [ ] `extract_intent`: ขยาย `ctx` ที่ส่งเข้า call 1 ให้มี slots ใหม่ (สำหรับ LLM จริง; mock ไม่ใช้)
- [ ] (ไม่บังคับ) chips แนะนำ follow-up หลังผล เช่น "แล้วเมื่อวานล่ะ" ต่อจาก UC-01/02/03 เหมือนที่ UC-04 มี chip "อันดับ 1 มีปัญหาอะไรบ้าง" อยู่แล้ว

### 5.6 ข้อ 9 — เพิ่ม `messages` ใน state

**รูปแบบ `[proposal]`:**

- **เก็บ:** ข้อความผู้ใช้ + ข้อความตอบสุดท้ายที่ผู้ใช้เห็น (`reply.text` จากทุกเส้นทาง: synthesize, fb_*, glossary, defer) · **ไม่เก็บ:** tool call, `result`, การ์ด, chips, trace (ตรงกับ R-L7-2/R-L7-8)
- **ชนิด:** `messages: Annotated[list[dict], append_capped]` โดยแต่ละรายการ `{"role": "user" หรือ "assistant", "content": str, "kind": "answer" หรือ รหัส fallback เช่น "FB-03"}` — ใช้ dict ธรรมดาและ reducer ที่เขียนเอง (`app/memory.py` ใหม่) แทน `add_messages` ของ LangChain เพราะ POC ไม่ได้ใช้ message object ของ LangChain และต้องการคุมการตัด **ตอนเขียน** (trim ตอนสร้าง prompt ไม่ลดขนาดที่ลง Postgres)
- **Reducer `append_capped(old, new)`:** ต่อท้ายแล้วตัดให้เหลือ `2 × MEMORY_MAX_TURNS` รายการ โดยตัดเป็นคู่ (user+assistant) เสมอ ไม่ให้เหลือ assistant โดดเดี่ยวนำหน้า
- **ผู้เขียน:** node ใหม่ `remember` เป็น node สุดท้ายของ **ทุกเส้นทาง** (เปลี่ยน edge ของ 10 node ที่ต่อ END อยู่ตอนนี้: `synthesize`, `fb_out_of_domain`, `fb_ambiguous`, `fb_missing`, `fb_no_data`, `fb_rejected`, `fb_defer`, `fb_no_such_data`, `fb_unavailable`, `glossary` → `remember` → END) เขียนคู่ `[user_text, reply.text]` ครั้งเดียวต่อ turn → turn ที่ล้มกลางทางไม่ทิ้งครึ่งคู่
- **ข้อความที่ถูกปฏิเสธ:** ถ้า turn จบด้วย `status` = `invalid`/`forbidden` หรือ Input Guard จับรูปแบบ injection ให้เก็บ placeholder (เช่น "[ข้อความถูกปฏิเสธ]") แทนข้อความจริง → ไม่ให้ prompt injection ถูกเก็บแล้วป้อนเข้า LLM ซ้ำใน turn ถัดไป และ system prompt ของ call 1 ต้องระบุว่า history เป็น **ข้อมูล ไม่ใช่คำสั่ง**
- **ผู้อ่าน:** `extract_intent` ใส่ `history` = `messages` ล่าสุด `MEMORY_PROMPT_TURNS` รอบ (หนึ่งรอบ = คู่ user+assistant จึงสูงสุด 2×N ข้อความ) เข้า `ctx` ของ call 1 **ทุก turn** (DEC-19 — placeholder; ทางเลือกคือส่งเฉพาะเมื่อ `followup.detect` เจอ marker) และ call 2 (สรุปคำตอบ) **ไม่ได้รับ** `history` — `MockLLM` ไม่ใช้ (จึง **ยังพิสูจน์ผลดีของ `messages` ต่อความแม่น follow-up ไม่ได้จนกว่าจะมี `VllmLLM`**); ใน POC นี้ยืนยันได้แค่ว่าเก็บ/ตัด/ส่งเข้า `ctx` ถูกต้องและไม่เพิ่ม LLM call
- **Config (`app/config.py`, `.env.example`):** `MEMORY_MAX_TURNS`, `MEMORY_PROMPT_TURNS`, `MEMORY_MAX_CHARS` — ค่าเริ่มต้นชั่วคราว 3, 3 และ 500 ตัวอักษร (DEC-01, DEC-02; ค่า 500 เป็นการเดา) **เป็นตัวตั้งต้นสำหรับ sweep (2/3/5/10) ใน POC-2 ไม่ใช่ข้อสรุป** และยังไม่มีเพดาน token เพราะยังไม่ได้วัด tokenizer ของ Qwen
- **ความสัมพันธ์กับข้ออื่น:**
  - ข้อ 5 (slim state): `remember` ต้องอ่าน `reply.text` **ก่อน**ที่ finalize/scratch จะล้างหรือย้ายออกจาก state; ถ้าเลือก P2 (scratch ต่อ request) ให้อ่านจาก scratch
  - ข้อ 1/6 (prune): `keep_latest` เก็บ snapshot ล่าสุดซึ่งมี `messages` → เพิ่มการตรวจใน P2 ว่า slots และ `messages` รอดหลัง prune
  - ข้อ 7 (เจ้าของ thread): `messages` มีทะเบียน/ชื่อคนขับ → ผูกกับเจ้าของและลบพร้อม thread (`adelete_thread`) แล้ว
  - **ประวัติถาวรสำหรับ UI/audit ไม่ใช่หน้าที่ของ `messages`** (ถูกตัดและถูก prune) — ต้องมี chat_log แยก (R-L7-7, นอกแผนนี้)

### 5.7 งานย่อย — ข้อ 9

- [ ] `app/memory.py` (ใหม่): `append_capped`, `clip_text(text, MEMORY_MAX_CHARS)` (ตัดท้ายใส่ "…"; ใช้ทั้งตอนเขียนใน `remember` และตอนส่งเข้า `ctx.history`), ฟังก์ชันสร้าง placeholder ของข้อความที่ถูกปฏิเสธ
- [ ] `ChatState.messages` + `remember` node + แก้ edge ของ 10 node → `remember` → END; อัปเดตตัวเลข "15 nodes" ใน docstring/README เป็น 16
- [ ] `extract_intent`: ใส่ `history` ใน `ctx`
- [ ] `app/config.py` + `.env.example`: `MEMORY_MAX_TURNS`, `MEMORY_PROMPT_TURNS`, `MEMORY_MAX_CHARS`
- [ ] ตรวจว่า `turn_events` (SSE/JSON) ไม่เปลี่ยนลำดับ event และ `llm_calls` ต่อ turn เท่าเดิม

### 5.7a ข้อ 10 — กันสอง request ชนกันบน thread เดียว (DEC-08 — placeholder)

- **เหตุผล `[code]` + วิเคราะห์:** ค้นคำว่า lock / semaphore / 409 / concurrent ใน `app/main.py`, `app/graph.py`, `app/chat_db.py` (2026-12-12) **ไม่พบ lock ต่อ thread** และ saver ที่ใช้ pool ไม่ serialize ให้ `[lib]` (อ่านจาก source 3.3.0 ยังไม่ได้รัน) ข้อ 8–9 ทำให้แต่ละ turn เป็น read-modify-write ของ `messages`/`pending_tool` ถ้าสอง turn บน thread เดียวซ้อนกัน (กดส่งซ้ำ เปิดสองแท็บ) อาจอ่าน state เดียวกันแล้วเขียนทับกัน — **ผมยังไม่ได้ทดลองให้เกิดจริง** เทสต์ M15 จะเป็นตัวยืนยัน
- [ ] registry `dict[thread_id → asyncio.Lock]` (เช่น `app/thread_lock.py`) ขอ lock แบบไม่รอ (non-blocking) ใน `/api/chat`, `/api/chat/stream`, `/api/reset`; ถูกถืออยู่ → ตอบ 409 `THREAD_BUSY` โดยไม่แตะ graph
- [ ] ปล่อย lock ใน `finally` (รวมกรณีเกิด exception และ client ตัด SSE กลางทาง) และลบ entry ที่ว่างเพื่อไม่ให้ dict โตไม่หยุด
- [ ] ลำดับ: ตรวจเจ้าของ thread (ข้อ 7) ก่อนขอ lock
- **ข้อจำกัดของ placeholder:** ทำงานในโปรเซสเดียวเท่านั้น ถ้ารันหลาย worker/หลายเครื่องต้องใช้ advisory lock ของ Postgres ซึ่งยังไม่อยู่ในแผน · ยังไม่ได้ตรวจว่า `index.html` กันการส่งซ้ำระหว่างรอคำตอบอยู่แล้วหรือไม่
- **DoD:** เทสต์ M15 ผ่าน และไม่ทำให้ชุดเทสต์เดิมช้าลงหรือพังจากการเรียกต่อเนื่องบน thread เดียว

### 5.8 ทดสอบ

`tests/offline_test.py` (ไม่ใช้ DB) เพิ่มกรณีของ `followup.detect` และ `append_capped` (ตัดเป็นคู่, ไม่เกินเพดาน, ไม่เหลือ assistant นำหน้า) · `tests/test_memory.py` ใหม่ ใช้รูปแบบเดียวกับ `test_budget.py` (เปิด graph ด้วย `startup()`, ยิงหลาย turn ด้วย thread เดียว, ตรวจ state ด้วย `aget_state`) ต้องใช้ Postgres และ Mongo ที่ seed แล้วสำหรับ turn ที่เรียก tool จริง

| ID | สถานการณ์ (ผู้ใช้ทีละ turn) | ต้องเห็น |
|---|---|---|
| M1 | UC-01 ทะเบียน P → "แล้วประวัติเตือนของคันเดิมล่ะ" | tool = `warning_history`, plate = P, เวลาเดิม; `last_tool` อัปเดต |
| M2 | UC-03 ขับเร็วเกินกำหนดใน 7 วัน → "แล้ว 30 วันล่ะ" | tool = `event_log`, plate เดิม, `event_type` = SPEEDING, เวลาใหม่ |
| M3 | UC-04 ranking → "อันดับ 3 มีปัญหาอะไรบ้าง" | ได้คนอันดับ 3 (ไม่ใช่อันดับ 1), เวลาสืบทอดจาก ranking |
| M4 | ranking โดย manager แล้วถามต่อด้วย role = viewer | ไม่ resolve "อันดับ 1" (§5.4) → FB-03 พร้อมข้อความ "ยังไม่มี leaderboard" |
| M5 | "ดู risk score ใน 7 วันล่าสุด" (ขาดทะเบียน → FB-03) → "9ชอ-9928" | `pending_tool` ถูกเขียนหลัง FB-03; turn 2 รัน `risk_score` สำเร็จ, `pending_tool` ถูกล้าง, `fail_count` = 0 |
| M6 | UC-01 ทะเบียน P → "ไม่ใช่ ทะเบียน 2กข-5678" | tool/เวลาเดิม, entity ถูกแทนที่เป็น 2กข-5678 |
| M7 | UC-01 ทะเบียน P → ranking → "คันเดิม" | `last_plate` ถูกล้างหลัง ranking → ตก FB-03 **ไม่ใช้ P แบบเงียบ ๆ** |
| M8 | UC-01 → "risk score คืออะไร" (glossary) → "แล้วเมื่อวานล่ะ" | slots ไม่ถูกแตะ; turn 3 ใช้ tool/entity เดิม |
| M9 | fallback สองครั้งติด → Defer; แล้วถามคำถามปกติ | slots ไม่หายระหว่าง fallback, `fail_count` reset ตามพฤติกรรมเดิม |
| M10 | 2 thread พร้อมกัน | slots และ `messages` ไม่ปนกัน (S9) |
| M11 | `/api/reset` แล้วถาม "คันเดิม" | ไม่มี slot เหลือ → FB-03 |
| M12 | `messages` หลายรอบ | หลัง 2 turn มี 4 รายการสลับ user/assistant ไม่มี tool JSON; เกินเพดานแล้วเหลือ `2×MEMORY_MAX_TURNS` เป็นคู่ครบ; ข้อความถูกปฏิเสธเป็น placeholder; เนื้อหา assistant = `reply.text` ไม่เกิน `MEMORY_MAX_CHARS` (ข้อความยาวกว่านั้นถูกตัดท้ายทั้งใน state และ `ctx.history`) |
| M13 | restart process แล้วถามต่อ + prune `keep_latest` แล้วถามต่อ | slots และ `messages` ยังอยู่ (ต่อกับ P2 ของข้อ 6) |
| M14 | ทุกเส้นทางผ่าน `remember` | ทุก turn จบด้วยคู่ข้อความ 1 คู่ (รวมเส้น glossary, no_such_data, fb_unavailable, fb_defer) และ `llm_calls` ≤ 2 เท่าเดิม |
| M15 | ส่งสอง request พร้อมกันบน thread เดียว (ใช้ `MOCK_CALL1_MS` ให้ turn นานพอ) | ตัวหนึ่งสำเร็จ อีกตัวได้ 409 `THREAD_BUSY` โดยไม่แตะ graph; `messages` เป็นคู่ครบ และ slot ไม่เพี้ยน; thread อื่นไม่ถูกบล็อก; lock ถูกปล่อยแม้ turn ล้มเหลว |

**หมายเหตุ:** M1–M3, M5–M8 ที่เรียก tool จริงต้องมี Mongo; ถ้าไม่มี ใช้ `GOVERNED_MODE=inprocess` ก็ยังต้องมี Mongo — เคสที่ไม่เรียก tool (M4 ส่วนที่เตรียม state, M9–M11, M14 บางส่วน) รันได้โดยไม่ใช้ Mongo (ถ้า `aupdate_state` ใช้เตรียม state ได้ — ยังไม่ได้ยืนยัน)

### 5.9 ข้อที่ต้องตัดสินใจ (Phase 4)

> สรุปรวมพร้อม placeholder ที่ใช้ตอนนี้อยู่ในทะเบียน §8.0 (a→DEC-01, b→DEC-03, c→DEC-04, d→DEC-05, e→DEC-06, f→DEC-07, g→DEC-09; เพดานความยาวต่อข้อความ→DEC-02; lock→DEC-08; ส่ง history ทุก turn หรือไม่→DEC-19; LLM กับ slot ขัดกัน→DEC-20)

a. **ค่า `MEMORY_MAX_TURNS`/`MEMORY_PROMPT_TURNS`** — ตัวตั้งต้น 3/3 เป็นแค่ placeholder; ค่าจริงรอ sweep ใน POC-2 และ POC วัด resource บน server จริง (§6) พร้อมการวัด token ของ Qwen
b. **`pending_tool` หมดอายุเมื่อไร** — ข้อเสนอ: ล้างเมื่อ turn ถัดไปไม่เติม field ที่ขาดเลย (กันตอบทะเบียนข้ามไปอีกเรื่อง) · ทางเลือก: หมดอายุหลัง 1 turn เสมอ หรือค้างจนกว่าจะสำเร็จ
c. **หลัง `driver_ranking` ควรล้าง `last_plate`/`last_driver` ไหม** — ข้อเสนอ: ล้าง (กันสืบทอดผิดคัน); ทางเลือกคงไว้ ซึ่งสะดวกกว่าแต่เสี่ยงตอบผิดคัน
d. **เก็บข้อความ fallback ใน `messages` ไหม** — ข้อเสนอ: เก็บ (T5/T8 ต้องรู้ว่าเพิ่งถามอะไร) พร้อม `kind`; ทางเลือกเก็บเฉพาะคำตอบที่สำเร็จ
e. **`messages` ใช้ใน call 1 จริงหรือไม่** — ตอนนี้ mock ไม่อ่าน; ผลต่อความแม่น follow-up วัดไม่ได้จนกว่าจะเขียน `VllmLLM` — ทีมต้องยอมรับว่ารอบนี้พิสูจน์ได้แค่ flow
f. **รูปแบบ marker ของภาษาไทย** ใน `followup.detect` (ชุดคำที่ครอบคลุม) — เริ่มจากคำใน UC/ตัวอย่าง taxonomy แล้วขยายตามผลทดสอบ ไม่อ้างว่าครบ
g. **chat_log** แยกสำหรับ UI/audit — นอกแผนนี้ แต่ต้องตัดสินก่อนมี UI แสดงประวัติ

### 5.10 Definition of Done (Phase 4)

- เทสต์ M1–M15 ผ่าน และ `offline_test.py` ผ่าน
- ชุดเทสต์เดิม (`test_budget.py`, `test_stream.py`, `test_gov_http.py`, `run_scenarios.py` S1–S9) ผ่านโดยไม่แก้ expected: **จำนวน LLM call ต่อ turn ไม่เพิ่ม** และลำดับ event SSE เท่าเดิม
- slots และ `messages` ไม่มีผลดิบ (`result`) หรือ JSON ของ tool ปนอยู่ (ตรวจจาก `aget_state` หลังจบ turn)
- เอกสาร (README/`docs`) อัปเดตเรื่องจำนวน node, field ใหม่, สัญญา call 1 ใหม่

### 5.11 ความเสี่ยงเฉพาะ Phase 4

| ความเสี่ยง | ผลกระทบ | ลดความเสี่ยง |
|---|---|---|
| สืบทอด slot ผิดคัน/ผิดคน | ตอบข้อมูลคนอื่นโดยผู้ใช้ไม่รู้ | สืบทอดเมื่อมี marker เท่านั้น; ล้างหลัง ranking; แสดงการสืบทอดใน trace; เทสต์ M7 |
| กฎ marker ภาษาไทยไม่ครอบคลุม | follow-up บางแบบยังตก FB-03/OOD | ปล่อยตกแบบปลอดภัย (ถามผู้ใช้) ไม่เดา; ขยายชุดคำจากผลทดสอบ |
| ผลที่ได้จาก mock ไม่สะท้อน Qwen | สรุปความแม่นผิด | แยกเทสต์เชิง flow (กฎในโค้ด) ออกจากความแม่นของ LLM; ไม่รายงานตัวเลขความแม่น |
| แก้ edge 10 node ไป `remember` | regression ของเส้นทางเดิม | เทสต์ M14 + ชุดเทสต์เดิมเป็น gate |
| `messages` มีข้อมูลส่วนบุคคลและข้อความผู้ใช้ที่ไม่น่าเชื่อถือ | PDPA; prompt injection ซ้ำ | ผูกเจ้าของ thread (ข้อ 7), ลบพร้อม thread, placeholder สำหรับข้อความถูกปฏิเสธ, ระบุใน prompt ว่า history เป็นข้อมูล |
| ปรับสัญญา call 1 (คืน entity เมื่อ tool = None) | `VllmLLM` ต้องทำตาม | บันทึกสัญญาใหม่ใน `LLMClient`; เทสต์ `validate_call1` |
| lock ต่อ thread ทำงานในโปรเซสเดียว (DEC-08) | หลาย worker/หลายเครื่องยังชนกันได้ | บันทึกข้อจำกัด; ถ้าขยายให้ใช้ advisory lock ของ Postgres |

**ประมาณการ `[est]`:** ข้อ 8 ≈ 3.75 วัน (field + build_card/fb_missing 0.5 · followup + กฎ 1 · guard role 0.25 · ปรับ mock/สัญญา call 1 0.5 · เทสต์ 1.5) · ข้อ 9 ≈ 2.25 วัน (state + reducer + `remember` + edge 1 · ctx/config/`clip_text` 0.5 · เทสต์ 0.75) · ข้อ 10 ≈ 0.5 วัน (registry + 409 + `finally` 0.25 · เทสต์ M15 0.25) — ประเมินจากการอ่านโค้ด ไม่ใช่ค่าที่วัด

---

## 6. Next step (เลื่อน) — POC วัด resource บน server จริง

> **สถานะ:** **ยังไม่ทำตอนนี้** ทำเมื่อต่อกับ server จริงแล้ว (GPU + vLLM + Qwen + Postgres/Governed API ที่ใช้จริง) · **ไม่นับในยอดรวมวันของ §0**
> **ทำไมต้องรอ:** `MockLLM` ไม่ใช้ GPU และไม่อ่านประวัติ (`get_llm()` ยังเป็น mock อย่างเดียว) ตัวเลขเวลา/ขนาด/VRAM ที่วัดตอนนี้จึงไม่แทน resource จริง และไม่ควรนำไปรายงาน
> **ความสัมพันธ์กับข้อที่เคยตัด:** ข้อ 4 (วัดขนาด/การโตของตาราง) ที่ตัดออกจากแผนนี้ ย้ายมาอยู่ที่นี่ในรูป POC หลังต่อ server จริง เพราะเมื่อมี LLM และข้อมูลจริงตัวเลขจึงมีความหมาย (ข้อ 3 เรื่อง pin เวอร์ชันยังตัดอยู่ — ที่นี่ **บันทึก** เวอร์ชันที่ใช้ตอนวัดไว้ในรายงานเพื่ออ่านผลย้อนหลัง ไม่ใช่การ pin)
> **เป้าหมาย:** ยืนยันว่า (1) รันได้จริงบน GPU 24/32 GB ที่มี และ (2) การเก็บ slot + `messages` ไม่ทำให้ resource เกินจำเป็น — หา N และเพดานความยาวข้อความที่ "พอ" โดยไม่สิ้นเปลือง

### 6.1 เงื่อนไขก่อนเริ่ม (gate)

- [ ] Phase 1–4 เสร็จ (ต้องมี `messages` และ slot ใหม่ เพื่อมีตัวแปรให้เทียบ)
- [ ] เขียน `VllmLLM` แล้ว และสัญญา call 1 ใหม่ (§5.3) ใช้ได้กับโมเดลจริง
- [ ] ทราบ **รุ่น Qwen + quantization + เวอร์ชัน vLLM + รุ่น GPU** (ค้างถาม P1 ใน B.1 §4 ข้อ 1) และ P1 ให้ **เพดาน prompt token/turn, เป้า latency, งบ GPU** (D-L7-7)
- [ ] มี Postgres และ Governed API/Mongo ที่ใช้ทดสอบได้ใกล้เคียงของจริง
- [ ] ข้อมูลทดสอบเป็นข้อมูล seed (ไม่ใช้ข้อมูลคนขับจริงถ้าไม่จำเป็น) และ log/ผลวัดไม่ออกนอกเครื่อง (`LANGSMITH_TRACING=false`)

### 6.2 ตัวแปรที่เทียบ

| รหัส | state | หมายเหตุ |
|---|---|---|
| A | slots อย่างเดียว (N = 0) | baseline = POC + ข้อ 8 |
| B2 / B3 / B5 / B10 | slots + `messages` โดย `MEMORY_MAX_TURNS` = `MEMORY_PROMPT_TURNS` = 2 / 3 / 5 / 10 | ตัว sweep ค่า N (ใน plan ตั้ง 3 เป็น placeholder) |
| C | B ที่ดีที่สุด + เพดานความยาวต่อข้อความ `MEMORY_MAX_CHARS` เทียบกับไม่จำกัด | ตัวช่วยตัดสิน DEC-02 |

mem0 (V4) ไม่รวมที่นี่ — อยู่ใน POC-2 แต่ควรใช้ harness และบทสนทนาชุดเดียวกัน เพื่อให้เทียบกับ D2 ได้ตรงกัน

### 6.3 Resource ที่ต้องวัด

| # | resource | วัดอะไร | วิธีวัด `[proposal]` | ใช้ตัดสินเรื่อง |
|---|---|---|---|---|
| R1 | **Prompt token** | token ต่อ turn ของ call 1 และ call 2 แยกเป็น: system prompt, tool schema, history, slots/`ctx` | tokenizer ของ Qwen รุ่นที่ serve + chat template (ขั้นตอน B.1 §3.3) หรือค่า usage ที่ vLLM ตอบกลับ | เพดาน token/turn, N, `MEMORY_MAX_CHARS` |
| R2 | **GPU VRAM / KV cache** | VRAM รวม, สัดส่วน KV cache ที่ใช้, จำนวน request ที่รับพร้อมกันก่อนต้องรอคิว ที่ concurrency 1 / 5 / 10 | `nvidia-smi` + metrics ของ vLLM (`/metrics` ชื่อ metric ตามเวอร์ชัน) | ว่า N ทำให้รับ concurrent ได้น้อยลงเท่าไร |
| R3 | **Latency ต่อ turn** | p50/p95 end-to-end, เวลา call 1, เวลาถึง token แรกของ call 2, เวลาถึง SSE event แรก, เวลา tool call (Governed API) แยกต่างหาก | จับเวลาในสคริปต์วัด + ดูว่า `trace` เดิมมีเวลาต่อ node พอไหม ไม่พอค่อยเพิ่ม timer ที่เปิดด้วย env | N ที่คุ้ม, ว่าคอขวดคือ LLM / DB / Governed API |
| R4 | **เวลา checkpoint** | เวลาโหลด state (`aget_state`) และเวลาเขียน checkpoint ต่อ turn | ครอบ timer รอบ saver ในสคริปต์วัด; เทียบ A กับ B | ว่า `messages` ทำให้ช้าลงจริงไหม |
| R5 | **พื้นที่ Postgres** | จำนวนแถวและขนาดของ `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` ต่อ turn และต่อ thread; ผลก่อน-หลัง prune | `count(*)` + `pg_total_relation_size` หลังสคริปต์สนทนายาว (เช่น 20 turn) เทียบ A กับ B | ตัดสินข้อ 5 (P1 / P2 / ข้าม), ค่านโยบาย prune ที่เสนอ DPO |
| R6 | **Postgres connection / pool** | connection ที่ใช้งาน/ว่าง, เวลารอ pool ที่ concurrency 1 / 5 / 10 / สูงกว่า | `pg_stat_activity` + ตัวนับเวลารอ pool | ค่า `PG_POOL_MIN/MAX` ที่พอ |
| R7 | **CPU / RAM ของ process** | CPU/RAM ของแอป (uvicorn) และ Postgres; RAM โตตามเวลาไหม | `docker stats` หรือ `psutil` ระหว่าง soak | ขนาดเครื่อง/คอนเทนเนอร์ |
| R8 | **จำนวน LLM call ต่อ turn** | ≤ 2 หรือไม่ รวมเส้น fallback และ call ที่ล้มเหลว (ไม่ retry) | `llm_calls` ใน state/trace (มีอยู่แล้ว) กับโมเดลจริง | ยืนยันเพดาน ≤ 2 |
| R9 | **ความถูกต้องภายใต้ concurrency** | สอง request พร้อมกันบน thread เดียว: `messages` เป็นคู่ครบ, slot ไม่เพี้ยน | สคริปต์ยิงพร้อมกัน (ผูกกับช่องว่าง "lock ต่อ thread" ถ้าทีมเพิ่มลง plan) | ต้องมี lock/409 ไหม |
| R10 | **Soak** | รันต่อเนื่อง (หลาย thread, หลาย turn) แล้วดู latency drift, RAM, ขนาด DB, และผลของ prune ระหว่างรัน | สคริปต์วนยิง + เก็บค่า R3/R5/R7 เป็นช่วงเวลา | ความเสถียร + อัตราการโตจริง |
| R11 | **ด้านคุณภาพ (เพื่อให้คำว่า "optimize" มีความหมาย)** | ผ่าน/ไม่ผ่านของสคริปต์ follow-up T1–T8 (M1–M12) ต่อแต่ละตัวแปร | ใช้เคสเดิมใน §5.8 กับ Qwen จริง; **เป็น pass/fail ของ flow ไม่ใช่ benchmark ความแม่น** | ถ้า N ลดแล้วผ่านเท่าเดิมแปลว่าประหยัดได้โดยไม่เสีย |

### 6.4 วิธีรัน

- สคริปต์เดียว (ใหม่ เช่น `scripts/resource_poc.py`) ยิงบทสนทนาชุดเดียวกันกับทุกตัวแปรผ่าน `/api/chat/stream` ตามจริง เปลี่ยนตัวแปรด้วย env (`MEMORY_MAX_TURNS`, `MEMORY_PROMPT_TURNS`, ...) โดย **ไม่แก้โค้ดแอป** นอกจาก timer ที่เปิด/ปิดด้วย env
- ชุดบทสนทนา: เคส M1–M12, บทสนทนายาว ≥ 20 turn ต่อ thread (เพื่อให้ถึงเพดาน N), และชุดหลาย thread พร้อมกัน
- ทุกตัวแปรรันซ้ำหลายรอบ มี warm-up ก่อนเริ่มวัด รายงาน p50/p95 ไม่ใช่ค่าเดียว
- เก็บผลเป็น CSV พร้อมบันทึก รุ่นโมเดล/quantization/vLLM/GPU/เวอร์ชันไลบรารีที่ใช้ตอนวัด

### 6.5 ผลที่ส่งมอบ

1. ตารางผลต่อตัวแปร × resource (R1–R11) พร้อมเงื่อนไขการวัด
2. ค่าแนะนำ **N** และ **`MEMORY_MAX_CHARS`** (ปิด DEC-01 และ DEC-02)
3. ข้อสรุปว่าจะทำข้อ 5 (ลดขนาด state) แบบ P1 / P2 หรือข้าม (ปิด DEC-16) — ตอนนี้ยังไม่มีตัวเลขรองรับ
4. อัตราการโตของตารางต่อ turn/thread เพื่อเสนอค่า `PRUNE_COMPACT_AFTER_H` / `RETENTION_DAYS` ให้ SCGJWD/DPO
5. ค่า `PG_POOL_MIN/MAX` และจำนวน concurrent ที่รองรับบน GPU ที่มี
6. ตัวเลข "Postgres + last-N" ด้าน latency/VRAM ที่ส่งเข้า **D2 (ฟันธง)** คู่กับตัวเลข mem0 จาก POC-2

### 6.6 เกณฑ์ผ่าน

ยังไม่กำหนดตัวเลขเอง — ใช้ค่าจาก P1 (เพดาน token/turn, เป้า latency, งบ GPU) ถ้า P1 ยังไม่ให้ ใช้รูปแบบเกณฑ์นี้ไปก่อน: **(ก)** ไม่เกินเพดานของ P1 ในทุก R1–R3, **(ข)** R8 = ไม่เกิน 2 call, **(ค)** R11 ของตัวแปรที่เลือกไม่แย่กว่า A, **(ง)** R10 ไม่มี RAM/latency โตต่อเนื่อง

### 6.7 ข้อควรระวัง

- **VRAM ของ vLLM:** เท่าที่ผมทราบ vLLM จอง memory ส่วนใหญ่ไว้ล่วงหน้าตามค่า `gpu_memory_utilization` ดังนั้นตัวเลขจาก `nvidia-smi` อย่างเดียวจะนิ่งและบอกอะไรไม่ได้ ต้องดู KV cache usage และจำนวน request ที่รับพร้อมกันแทน (ความรู้ทั่วไป **ยังไม่ได้ยืนยันกับเวอร์ชันที่จะใช้**)
- การเก็บข้อมูลลง Postgres ไม่ใช้ VRAM โดยตรง VRAM เปลี่ยนผ่านจำนวน token ใน prompt (KV cache) และจำนวน request พร้อมกันเท่านั้น — เป็นข้อสมมติที่ R2 ต้องยืนยัน
- ผลใช้ได้กับ config ที่วัดเท่านั้น (รุ่นโมเดล, quantization, GPU, vLLM) เปลี่ยน config ต้องวัดใหม่
- ตัวเลขจาก `MockLLM` ห้ามนำมารายงานเป็น resource
- เคส R11 เป็นการดูว่า flow ยังผ่านเมื่อลด N ไม่ใช่การวัดความแม่นของโมเดล

**ประมาณการ `[est]`:** harness + ปรับ timer ≈ 1 วัน · รันเมทริกซ์ตัวแปร × concurrency ≈ 1–1.5 วัน · soak + วิเคราะห์ + รายงาน ≈ 1–1.5 วัน → **≈ 3–4 วัน** (ไม่รวมในยอดรวมของ §0; ขึ้นกับการเข้าถึง server)

---

## 7. ความเสี่ยง

| ความเสี่ยง | ผลกระทบ | ลดความเสี่ยง |
|---|---|---|
| `aprune` ไม่มี/พฤติกรรมต่างในเวอร์ชันที่เครื่องทีมใช้จริง (เวอร์ชันไม่ได้ถูกตรึง) | prune ใช้ไม่ได้ | เทสต์ P1–P7 บนเวอร์ชันที่ติดตั้งอยู่ และบันทึกเวอร์ชันนั้นไว้กับผลเทสต์ |
| `keep_latest` ลบประวัติ snapshot | debug/time-travel ย้อนหลังไม่ได้ | ใช้ compact เฉพาะ thread ที่ idle; เก็บ trace ผ่านทางอื่นถ้าต้องการ; ระบุในเอกสาร |
| prune ซ้อนกัน / ชนกับ turn | `SerializationFailure`, `DeadlockDetected` | รันทีละตัว; retry 1 ครั้ง; เทสต์ P3 |
| ตั้ง retention เอง | ผิดนโยบาย PDPA | ค่าเริ่มต้นปิด; ให้ DPO กำหนด |
| ตรวจเจ้าของ thread จาก `user_id` ใน body | ปลอมได้ (POC เท่านั้น) | ติดป้ายว่าเป็น DEV SIM; production ใช้ JWT ที่ Go ตรวจ |
| แก้ state (ข้อ 5) กระทบ node จำนวนมาก | regression | ชุดเทสต์เดิมเป็น gate; ทำเมื่อทีมตัดสินแล้วเท่านั้น |
| ความเสี่ยงเฉพาะของข้อ 8–10 (สืบทอด slot ผิดคัน, marker ภาษาไทยไม่ครอบคลุม, mock ไม่สะท้อน Qwen, แก้ edge 10 node, PII/injection ใน `messages`) | ตอบผิดคัน/regression/PDPA | ดูตารางใน §5.11 |

---

## 8. ข้อที่ต้องยืนยัน / ตัดสินใจ

### 8.0 ทะเบียนการตัดสินใจ (decision register)

> **วิธีใช้:** ทุกเรื่องด้านล่าง **ยังไม่ได้ตัดสิน** คอลัมน์ "placeholder ✱" คือค่า/ทางเลือกชั่วคราวที่ใช้ทำงานต่อไปได้เลย **ห้ามถือเป็นข้อสรุป** เมื่อมีการตัดสินจริง ให้แก้ที่ทะเบียนนี้ที่เดียว แล้วปรับส่วนที่อ้างถึง (§5.x, §2–§4, §6) ให้ตรงกัน · ตัวเลขใน placeholder ที่ไม่มีหลักฐานรองรับระบุไว้ว่า "เดา"

**กลุ่ม ก — ทีมตัดสินเอง (เกี่ยวกับ Phase 4)**

| ID | เรื่องที่ต้องตัดสิน | placeholder ✱ ที่ใช้ตอนนี้ | ผู้ตัดสิน · เมื่อไร | ถ้าเปลี่ยนจะกระทบ | อ้างอิง |
|---|---|---|---|---|---|
| DEC-01 | จำนวน turn ที่เก็บ/ส่งเข้า LLM (`MEMORY_MAX_TURNS`, `MEMORY_PROMPT_TURNS`) | 3 / 3 (เดา ไม่มีหลักฐานว่าดีกว่า 2 หรือ 5) | ทีม · หลังวัดบน server จริง (§6: R1–R4, R11) | แก้ config เท่านั้น | §5.9 a |
| DEC-02 | เพดานความยาวต่อข้อความ (`MEMORY_MAX_CHARS`) | 500 ตัวอักษรต่อข้อความ ตัดท้ายใส่ "…" (เดา) | ทีม · หลังวัด R1 | แก้ config เท่านั้น | เพิ่มใหม่ |
| DEC-03 | `pending_tool` หมดอายุเมื่อไร | ล้างเมื่อ turn ถัดไปไม่เติม field ที่ขาดเลย | ทีม · ก่อนเขียน `fb_missing` และกฎ R5 | กฎ R5, เทสต์ M5 | §5.9 b |
| DEC-04 | ล้าง `last_plate`/`last_driver` หลัง `driver_ranking` ไหม | ล้าง | ทีม · ก่อนเขียน `build_card` | กฎ R6, เทสต์ M7 | §5.9 c |
| DEC-05 | เก็บข้อความ fallback ใน `messages` ไหม | เก็บ พร้อม `kind` | ทีม · ก่อนเขียน `remember` | node `remember`, เทสต์ M12/M14 | §5.9 d |
| DEC-06 | ยอมรับไหมว่ารอบนี้พิสูจน์ได้แค่ flow ไม่ใช่ผลของ `messages` ต่อความแม่น follow-up | ยอมรับ (จนกว่าจะมี `VllmLLM`) | ทีม · ก่อนรายงานผล | วิธีรายงานผล | §5.9 e |
| DEC-07 | ชุดคำ marker ภาษาไทยใน `followup.detect` | คำใน UC/taxonomy เช่น "คันเดิม", "คนนั้น", "แล้ว…ล่ะ", "ไม่ใช่…" ไม่อ้างว่าครบ | ทีม · ปรับตามผลทดสอบ | ชุดคำ + offline test | §5.9 f |
| DEC-08 | กันสอง request ชนกันบน thread เดียว | lock ต่อ thread ในโปรเซสเดียว ชนแล้วตอบ 409 `THREAD_BUSY` ไม่รองรับหลาย worker และยังไม่ได้ตรวจว่า UI กันส่งซ้ำไหม | ทีม (+ ทีม Go ถ้าจะรันหลาย worker) · ก่อนเริ่มข้อ 10 | งานข้อ 10, เทสต์ M15 | §5.7a |
| DEC-19 | ส่ง `history` เข้า call 1 ทุก turn หรือเฉพาะเมื่อ `followup.detect` เจอ marker (และ call 2 ควรได้ `history` ด้วยไหม) | ส่งทุก turn (`MEMORY_PROMPT_TURNS` รอบล่าสุด) เข้า call 1 เท่านั้น ไม่ส่งเข้า call 2 — ข้อเสีย: เสีย token ทุก turn แม้ข้อความปัจจุบันเข้าใจได้เอง | ทีม · หลังวัด R1/R3 ใน §6 | `extract_intent` (เงื่อนไขก่อนใส่ `ctx.history`), เทสต์ M12 | เพิ่มใหม่ (§5.6 ผู้อ่าน) |
| DEC-20 | ถ้า LLM (จาก `history`) กับ slot (จากโค้ด R1–R7) ได้ entity ต่างกัน ใช้ค่าไหน | slot ชนะ เพราะตรวจสอบเป็นโค้ดได้ ส่วนค่าที่ผู้ใช้พิมพ์ชัดในประโยคปัจจุบันชนะทั้งสองทางตามเดิม · ทุกครั้งที่ต่างกันให้บันทึกใน `trace` | ทีม · ก่อนเขียนกฎใน `resolve_context` | กฎ R1–R3, เทสต์ M1/M6 (เพิ่มเคส LLM กับ slot ขัดกัน) | เพิ่มใหม่ (§5.3) |

**กลุ่ม ข — ต้องถามคนอื่น (เกี่ยวกับ PDPA/การปฏิบัติการ)**

| ID | เรื่องที่ต้องตัดสิน | placeholder ✱ ที่ใช้ตอนนี้ | ผู้ตัดสิน · เมื่อไร | ถ้าเปลี่ยนจะกระทบ | อ้างอิง |
|---|---|---|---|---|---|
| DEC-09 | chat_log แยกสำหรับ UI/audit | ไม่ทำในรอบนี้ (นอกขอบเขต) | ทีม UI + DPO · ก่อนมี UI แสดงประวัติ หรือเมื่อ DPO ต้อง audit | ต้องเพิ่มงานใหม่; เกี่ยวกับ DEC-12, DEC-13 | §5.9 g; ข้อ 1 ด้านล่าง |
| DEC-10 | เข้ารหัส checkpoint ที่เก็บใน DB | ไม่ทำ (เก็บแบบ plaintext ใน DB บนเครื่อง) | DPO + คนดูแล key · ก่อนใช้กับข้อมูลจริง | ไลบรารีมี `EncryptedSerializer` (ผมเห็นไฟล์ในเวอร์ชันที่ติดตั้งในแซนด์บ็อกซ์ ยังไม่ได้ทดลองกับ POC) ต้องมีการจัดการ key | เพิ่มใหม่ |
| DEC-11 | endpoint แสดงรายการ thread ของผู้ใช้ | ไม่ทำ | ทีม UI · เมื่อ UI มีหน้ารายการแชต | ต่อยอดจากตาราง `thread_owner` (ข้อ 7) | เพิ่มใหม่ |
| DEC-12 | ไม่ใช้ resume/HITL/time-travel และรับได้ที่ `keep_latest` ทำให้ย้อนดู snapshot เก่าไม่ได้ | รับได้ และบันทึกในเอกสารว่าไม่ใช้ | ทีม · ตัดสินคู่กับ DEC-09 | นโยบาย prune ของข้อ 1 | ข้อ 3 ด้านล่าง; B.1 R-L7-8 §8.4 |
| DEC-13 | ระยะเก็บ (`RETENTION_DAYS`, `PRUNE_COMPACT_AFTER_H`) และต้องบันทึกการลบ (audit) ไหม | ปิด (None) + log WARN ตอน startup | SCGJWD/DPO · ก่อนใช้กับข้อมูลจริง | ข้อ 1; ถ้าต้อง audit → DEC-09 | ข้อ 1 ด้านล่าง |
| DEC-14 | ใครรัน prune ใน production | `scripts/prune_checkpoints.py` ตั้งเวลาด้วย cron/Task Scheduler ภายนอก (dry-run เป็นค่าเริ่มต้น) | ทีม Go/infra | แค่ตัวเรียก ไม่กระทบโค้ด | ข้อ 2 ด้านล่าง |
| DEC-15 | ใครออก `thread_id` และผูก user อย่างไร | client ออก UUID ตามเดิม server ตรวจรูปแบบและผูก `user_id` (ข้อ 7) | ทีม Go backend | ตาราง `thread_owner`, การตรวจใน `main.py` | ข้อ 6 ด้านล่าง |

**กลุ่ม ค — ตัดสินทีหลัง / รอข้อมูล**

| ID | เรื่องที่ต้องตัดสิน | placeholder ✱ ที่ใช้ตอนนี้ | ผู้ตัดสิน · เมื่อไร | ถ้าเปลี่ยนจะกระทบ | อ้างอิง |
|---|---|---|---|---|---|
| DEC-16 | ลดขนาด state (ข้อ 5): P1 / P2 / ข้าม | ข้ามไปก่อน (ใช้ prune ของข้อ 1 อย่างเดียว) | ทีม · หลังได้ผล R5 ใน §6 | node `finalize` หรือ scratch และการอ่านของ `remember` | ข้อ 7 ด้านล่าง |
| DEC-17 | ข้อมูลจาก P1 ที่ §6 ต้องใช้: รุ่น Qwen/quantization/vLLM/GPU, เพดาน token/turn, เป้า latency, งบ GPU | ยังไม่มี — ไม่บล็อก Phase 1–4 บล็อกเฉพาะ §6 | P1 · ก่อนเริ่ม §6 | เกณฑ์ผ่านของ §6 | ข้อ 10 ด้านล่าง; B.1 §4 ข้อ 1 |
| DEC-18 | ตัวเลขวัน/เวลาทั้งแผน | `[est]` จากการอ่านโค้ด | ทีม | ตาราง §0 | ข้อ 8 ด้านล่าง |

**เช็คตอนลงมือ (ไม่ใช่การตัดสินใจ):** `adelete_thread` ลบเท่าของเดิมไหมบนเวอร์ชันที่ติดตั้ง (ข้อ 4 ด้านล่าง) · `aupdate_state` ใช้เตรียมข้อมูลเทสต์ได้ไหม (ข้อ 5 ด้านล่าง)

### 8.1 รายการเดิม (คงไว้เพราะมีการอ้างเลขข้อจากส่วนอื่นของแผน)


1. **ใครกำหนด `RETENTION_DAYS` และ `PRUNE_COMPACT_AFTER_H`** (SCGJWD/DPO) และต้องบันทึกการลบ (audit) ไหม — ถ้าต้อง ต้องมี chat_log/audit แยก ซึ่งแผนนี้ไม่ครอบคลุม
2. **ใครรัน prune** ใน production: cron ภายนอก, งานใน Go backend, หรือ background task ในบริการ Python
3. **รับได้ไหมที่ compact (`keep_latest`) ทำให้ย้อนดู snapshot เก่าไม่ได้**
4. **`adelete_thread` ลบเท่ากับของเดิมไหม** บนเวอร์ชันที่ติดตั้งอยู่ (ยืนยันด้วยเทสต์ในข้อ 2)
5. **`aupdate_state` ใช้เตรียมข้อมูลเทสต์ได้ไหม** (ถ้าไม่มี Mongo)
6. **ใครออก `thread_id` ในระบบจริง** และผูกกับ user/conversation อย่างไร (ข้อเสนอเดิม: Go backend ออกและตรวจ) — คุยกับเจ้าของ Go backend; ถ้า Go ออก id ข้อ 7 ในแผนนี้จะเหลือแค่การตรวจรูปแบบ + ตรวจเจ้าของฝั่ง Python
7. ข้อ 5: P1 หรือ P2 หรือข้าม — ทีมตัดสิน
8. ตัวเลขเวลา/วันในแผนทั้งหมดเป็นการประเมินจากการอ่านโค้ด ไม่ใช่ค่าที่วัด
9. **ข้อ 8–10 (Phase 4):** ข้อที่ต้องตัดสินใจอยู่ใน §5.9 (a–g) และทะเบียน §8.0 — เช่น ค่า N, อายุของ `pending_tool`, ล้าง entity หลัง ranking ไหม, เก็บข้อความ fallback ไหม, ยอมรับว่ารอบนี้พิสูจน์ได้แค่ flow จนกว่าจะมี `VllmLLM`
10. **POC วัด resource (§6):** ต้องรู้รุ่น Qwen/quantization/vLLM/GPU และเพดาน token/เป้า latency/งบ GPU จาก P1 ก่อนเริ่ม; ใครให้สิทธิ์เข้า server จริงและเมื่อไร

---

## 9. ลำดับ commit ที่แนะนำ

1. `refactor(chat_db): delete_thread via saver.adelete_thread; reset surfaces errors`
2. `feat(chat_db): list_idle_threads + prune_threads (keep_latest/delete) + config knobs (default off)`
3. `feat(scripts): prune_checkpoints CLI (dry-run default)`
4. `test: test_prune P1–P7`
5. `feat(thread): thread_owner table + ownership check + thread_id validation`
6. `test: test_thread_owner`
7. (ตามผลตัดสิน) `refactor(graph): slim checkpointed state (P1 or P2)`
8. `feat(state): ChatState slots for memory across turns (last_tool/plate/driver/time/event_type, pending_tool, slots_role)`
9. `feat(followup): rule-based follow-up detector + inheritance rules R1–R7 in extract_intent/resolve_context`
10. `feat(llm): call-1 contract returns entities even when tool is None; ctx carries slots`
11. `feat(graph): role guard for last_ranking (slots_role)`
12. `feat(memory): messages channel with append_capped + remember node (all paths) + config knobs`
13. `feat(api): per-thread lock, 409 THREAD_BUSY`
14. `test: offline tests for followup.detect / append_capped / clip_text; test_memory M1–M15`
15. (เลื่อน — หลังต่อ server จริง) `chore(poc): resource measurement harness (R1–R11)`
