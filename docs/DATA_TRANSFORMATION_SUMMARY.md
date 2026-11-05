# รายงานสรุปงานที่ทำ & Data Transformation Mapping (i-Dreams Dataset)

เอกสารนี้จัดทำขึ้นเพื่ออธิบาย **(1) สิ่งที่ได้ดำเนินการทั้งหมดในโฟลเดอร์ `work-space/chatbot-with-idream`** และ **(2) รายละเอียดการแปลงข้อมูล (Data Transformation) จากชุดข้อมูลดิบ `data-sample/i-Dreams` ไปเป็นตารางฐานข้อมูลและ Entity ต่าง ๆ อย่างละเอียดทุก Field**

---

## ส่วนที่ 1: สรุปสิ่งที่ได้ทำไปทั้งหมด (What Was Done)

### 1.1 การจัดโครงสร้างโปรเจกต์ใหม่ (`work-space/chatbot-with-idream`)
สร้างโปรเจกต์แยกเป็นอิสระ มีองค์ประกอบตาม Architecture Diagram:
- **`scripts/generate_data.py`**: สคริปต์ทำ Data Cleansing, Time Re-basing, Identity Mapping, Event Extraction, คำนวณ Risk Score และบันทึกเป็น CSV พร้อมใช้งาน
- **`scripts/seed_mongo.py`**: สร้าง collection + index และ bulk load ข้อมูลเข้า MongoDB (`legacy/scripts/load_db.py` + `legacy/db/schema.sql` เป็นตัวโหลดเข้า Postgres แบบเดิม ไม่ได้ใช้แล้ว)
- **`docker-compose.yml`**: เซอร์วิส PostgreSQL 16 (Port `5433` เลี่ยงการชนกับ 5432 บนเครื่อง)
- **`app/governed_api.py`**: Layer **Governed API Tool Service** ที่ครอบคลุม:
  1. *Authentication & RBAC*: ตรวจสอบ Role (`manager`, `viewer`)
  2. *Input Guard*: ดักจับ SQL Injection และ Prompt Injection ก่อนถึง Database
  3. *Pydantic Schema Validation*: ตรวจสอบโครงสร้าง Parameters และรูปแบบทะเบียนไทย
  4. *Temporal Normalizer (`app/timeparse.py`)*: แปลงวลีเวลาภาษาไทยเป็นช่วง Timestamp (`+07:00`)
  5. *Safety Limit*: บังคับ Hard-limit ไม่เกิน 20 แถว
  6. *Parameterised Read-Only SQL*: ป้องกัน Injection และทำงานแบบ Read-only session
- **`app/llm.py` (Mock LLM Blackbox)**: ทำหน้าที่แทนโมเดลจริงโดยใช้ Interface เดียวกัน (`extract_intent` สกัด Tool JSON, `synthesize` เรียบเรียงภาษาไทย) สามารถเสียบโมเดลจริง (เช่น Gemini/OpenAI API) แทนที่ได้ทันที
- **`app/graph.py` (LangGraph Flow)**: StateGraph จัดการ State Machine, Conditional Edges และ Memory (จำบทสนทนาก่อนหน้า เช่น ถามอันดับแล้วถามต่อ "อันดับ 1 มีปัญหาอะไร")
- **`app/static/index.html` (POC One-Page UI)**: หน้าจอทดสอบแบบ Single Page ไม่มี Textbox อิสระ แต่เป็นปุ่ม Scenario ให้กดถาม-ตอบ พร้อมแสดงแท็ก Use Case, UI Component, Quick-reply chips และ Trace Debugger
- **`tests/smoke_test.py`**: Automated Integration Tests ทดสอบทั้ง 18 Scenario ครอบคลุมทุกเส้นทางและทุกเงื่อนไข

### 1.2 การจัดหมวดหมู่และ Reindex Use Cases / Fallbacks
ปรับรหัส Use Case เดิม (`REQ-xx`, `Case A–F`) ให้ต่อเนื่อง พร้อมเชื่อมโยงกับโค้ดจริง:
- **UC-01** (เดิม `REQ-02`): Driver Risk Score
- **UC-02** (เดิม `REQ-03`): Warning History (เหตุการณ์ระดับอันตราย/วิกฤต Level 2–3)
- **UC-03** (เดิม `REQ-04`): AI Event Log (เหตุการณ์ตรวจจับทั้งหมด Level 1–3)
- **UC-04** (เดิม `REQ-09`): Driver Ranking / Leaderboard
- **UC-05** (เดิม `REQ-07`): Trip Timeline Reconstruction
- **FB-01 ถึง FB-05**: กลยุทธ์ Fallback ตามเอกสารเดิม (Out-of-domain, Ambiguous, Missing parameter, No data, Defer เมื่อล้มเหลว 2 ครั้งติด)
- **GR-01, GR-02**: กลไก Guardrail จาก Diagram (SQL/Prompt Injection reject, RBAC reject)

---

## ส่วนที่ 2: การจัดการและแปลงข้อมูลดิบ (i-Dreams Data Transformation)

ชุดข้อมูลดิบ `i-Dream-Sample_dataset.csv` มีขนาด 52,770 แถว และ 135 คอลัมน์ โดยแต่ละแถวแทน **ช่วงเวลา 60 วินาที (1 นาที)** ของการขับขี่รถบรรทุก

### 2.1 การทำ Data Cleansing เบื้องต้น
1. **ตัดคอลัมน์เกิน (Trailing Unnamed Columns)**: คอลัมน์ `Unnamed: 85` ถึง `Unnamed: 134` จำนวน 50 คอลัมน์ที่เป็นค่าว่างทั้งหมด ถูกตัดออก
2. **ตัดคอลัมน์คั่นตาราง**: ตัดคอลัมน์ `check`, `Check`, `Check.1`, `Check.2` ซึ่งเป็นค่าคั่นประเภทตัวเลข `1` ใน CSV ดั้งเดิมทิ้ง

### 2.2 การสร้างตัวตนจำลอง (Identity Mapping)
ข้อมูลจริงไม่มีทะเบียนหรือชื่อคนขับ มีเพียง Anonymous UUID:
- **`vehicle_uuid_`** (8 UUIDs): แปลงเป็น `vehicle_no` (`V001`–`V008`) และสุ่มสร้างป้ายทะเบียนไทย เช่น `1ฉอ-7924`, `9คว-7912` (บันทึกใน `data/generated/mapping_vehicles.csv`)
- **`driver_uuid_`** (10 UUIDs): แปลงเป็น `driver_id` (`D001`–`D010`) และสุ่มจับคู่ชื่อ-นามสกุลไทยจำลอง เช่น `สมศักดิ์ มั่นคง`, `กิตติพงษ์ แก้วมณี` (บันทึกใน `data/generated/mapping_drivers.csv`)

### 2.3 การเลื่อนเวลา (Time Re-basing: Compress Mode 52 วัน)
- **ปัญหาเดิม**: ข้อมูลดิบเกิดขึ้นในปี 2021-09-20 ถึง 2022-05-17 (มี 52 วันที่มีการขับจริง กระจายใน 8 เดือน) หาก Shift แบบปกติข้อมูลจะกระจัดกระจายและไม่มีข้อมูลช่วงนี้
- **วิธีแปลง**: นำ 52 วันที่มีการขับขี่ มา Mapping แบบลำดับเดิมเข้าสู่ช่วง 52 วันปฏิทินย้อนหลัง โดยใหัวันสุดท้ายจบที่ **"วันนี้" (2026-10-12)**
- **ผลลัพธ์**: ข้อมูลใหม่อยู่ในช่วง **2026-08-22 ถึง 2026-10-12** โดยยังคงรักษาเวลาในรอบวัน (Time of day) และป้องกันไม่ให้คนขับคนเดียวกันมีทริปซ้อนทับกัน

---

## ส่วนที่ 3: ตารางแจกแจง Field-by-Field (i-Dreams Raw Fields -> Transformation -> Target Database)

ตารางด้านล่างแสดงการจัดการกับทุกกลุ่มฟิลด์ใน i-Dreams ว่าถูกนำไปทำอะไรและจัดเก็บไว้ที่ไหน:

| กลุ่มข้อมูลดิบ | ฟิลด์ข้อมูลดิบใน CSV (`i-Dreams`) | ความหมายในข้อมูลเดิม | สิ่งที่นำไปทำ / การ Transformation | ฟิลด์และตารางปลายทาง |
|---|---|---|---|---|
| **Trip & Entity Identifiers** | `trip_uuid_` | รหัส UUID ของทริป | ใช้เป็น Primary Key ประจำทริป และ Foreign Key ของ Event | `driver_trip_histories.trip_id`<br>`driver_events.trip_id` |
| | `driver_uuid_` | รหัส UUID ของคนขับ | Map เข้ากับตาราง `mapping_drivers` เพื่อออกรหัส `D00x` และชื่อภาษาไทย | `driver_trip_histories.driver_id`<br>`driver_trip_histories.driver_name`<br>`driver_events.driver_id`<br>`driver_events.driver_name` |
| | `vehicle_uuid_` | รหัส UUID ของตัวรถ | Map เข้ากับตาราง `mapping_vehicles` เพื่อออกรหัส `V00x` และป้ายทะเบียนไทย | `driver_trip_histories.vehicle_no`<br>`driver_trip_histories.license_plate`<br>`driver_events.license_plate` |
| | `vehicle_class_` | ประเภทรถ (`Truck`) | ดึงค่าประเภทรถมาเก็บตรง ๆ | `driver_trip_histories.vehicle_class` |
| **Timestamps & Durations** | `trip_start_`, `tirp_start_time` | วันที่และเวลาเริ่มทริป (UTC) | นำมาประกอบเป็น DateTime แล้วบวก Time Shift Re-base (52 วันถึงวันนี้) โดยเก็บเวลาเดิมไว้ตรวจสอบด้วย | `driver_trip_histories.trip_start`<br>`driver_trip_histories.source_trip_start` |
| | `trip_end_` | วันที่และเวลาสิ้นสุดทริป | นำมาบวก Time Shift Re-base | `driver_trip_histories.trip_end` |
| | `grpby_seconds` | วินาทีสะสมภายในทริป (60, 120, ...) | 1. ค่าสูงสุดของแต่ละทริป = ความยาวทริปทั้งหมด (วินาที)<br>2. ใช้คำนวณเวลาเกิดเหตุการณ์ย่อยของแต่ละแถว: `trip_start + (grpby_seconds - 60)` | `driver_trip_histories.duration_s`<br>`driver_events.occurred_at` |
| **Telemetry & GPS** | `ME_Car_speed_mean` | ความเร็วเฉลี่ยจาก Mobileye (km/h) ในหน้าต่าง 60s | 1. หาค่าเฉลี่ยทั้งทริป<br>2. บันทึกความเร็วขณะเกิดเหตุการณ์แต่ละจุด | `driver_trip_histories.avg_speed_kmh`<br>`driver_events.speed_kmh` |
| | `GPS_distances_sum` | ระยะทางสะสม (เมตร) ในหน้าต่าง 60s | รวมผลรวมทั้งทริปแล้วหาร 1000 เพื่อแปลงเป็นกิโลเมตร (ถ้าว่างทั้งทริปให้เป็น `NULL`) | `driver_trip_histories.distance_km` |
| | `GPS_spd_mean` | ความเร็วเฉลี่ยจาก GPS | ซ้ำซ้อนกับ `ME_Car_speed_mean` จึงใช้ค่าจาก Mobileye เป็นหลัก | *ไม่ได้เก็บลง DB* |
| **iDreams Risk Maps (Headway)** | `iDreams_Headway_Map_level_-1_{mean,sum}` | วินาทีที่ไม่มีรถด้านหน้า | ไม่ถือเป็นความเสี่ยง | *ตัดทิ้ง ไม่นำมาคิดคะแนน* |
| | `iDreams_Headway_Map_level_0_{mean,sum}` | วินาทีที่ขับระยะห่างปกติ | สภาวะขับขี่ปกติ | *ไม่สร้าง Event, ไม่คิดโทษ* |
| | `iDreams_Headway_Map_level_1_{mean,sum}` | วินาทีที่ขับจี้ท้าย (เตือน) | 1. รวมวินาทีระดับ L1 ทั้งทริป<br>2. ถ้า > 0 วินาที จะสร้าง Event `HEADWAY_L1` (Alert No `A0101`) พร้อมคูณถ่วงน้ำหนัก Penalty ×1.0 | `driver_trip_histories.headway_l1_s`<br>`driver_events` (Level 1) |
| | `iDreams_Headway_Map_level_2_{mean,sum}` | วินาทีที่ขับจี้ท้าย (อันตราย) | 1. รวมวินาที L2 ทั้งทริป<br>2. สร้าง Event `HEADWAY_L2` (`A0102`) ถ่วงน้ำหนัก Penalty ×3.0 | `driver_trip_histories.headway_l2_s`<br>`driver_events` (Level 2) |
| | `iDreams_Headway_Map_level_3_{mean,sum}` | วินาทีที่ขับจี้ท้าย (วิกฤต) | 1. รวมวินาที L3 ทั้งทริป<br>2. สร้าง Event `HEADWAY_L3` (`A0103`) ถ่วงน้ำหนัก Penalty ×10.0 | `driver_trip_histories.headway_l3_s`<br>`driver_events` (Level 3) |
| **iDreams Risk Maps (Overtaking)** | `iDreams_Overtaking_Map_level_0_{mean,sum}` | วินาทีการแซงปกติ | สภาวะปกติ | *ไม่สร้าง Event* |
| | `iDreams_Overtaking_Map_level_1,2,3_{mean,sum}` | วินาทีการแซงอันตราย/ผิดกฎหมาย (L1, L2, L3) | 1. รวมวินาที L1, L2, L3 ประจำทริป<br>2. สร้าง Event `OVERTAKING_L1..L3` (`A0201`–`A0203`) ถ่วงน้ำหนัก Penalty (×1.0, ×3.0, ×10.0) | `driver_trip_histories.overtaking_l1_s, l2_s, l3_s`<br>`driver_events` |
| **iDreams Risk Maps (Speeding)** | `iDreams_Speeding_Map_level_0_{mean,sum}` | วินาทีขับความเร็วปกติ | สภาวะปกติ | *ไม่สร้าง Event* |
| | `iDreams_Speeding_Map_level_1,2,3_{mean,sum}` | วินาทีขับความเร็วเกินกำหนด (L1, L2, L3) | 1. รวมวินาทีสะสมแยกตาม Level<br>2. สร้าง Event `SPEEDING_L1..L3` (`A0301`–`A0303`) ถ่วงน้ำหนัก Penalty (×1.0, ×3.0, ×10.0) | `driver_trip_histories.speeding_l1_s, l2_s, l3_s`<br>`driver_events` |
| **iDreams Risk Maps (Fatigue)** | `iDreams_Fatigue_Map_level_0_{mean,sum}` | วินาทีสภาวะตื่นตัวปกติ | สภาวะปกติ | *ไม่สร้าง Event* |
| | `iDreams_Fatigue_Map_level_1,2,3_{mean,sum}` | วินาทีตรวจพบอาการเหนื่อยล้า/ง่วง (L1, L2, L3) | 1. รวมวินาทีสะสมแยกตาม Level<br>2. สร้าง Event `FATIGUE_L1..L3` (`A0401`–`A0403`) ถ่วงน้ำหนัก Penalty (×1.0, ×3.0, ×10.0) | `driver_trip_histories.fatigue_l1_s, l2_s, l3_s`<br>`driver_events` |
| **Driving Events (Harsh Acceleration)** | `DEM_evt_ha_lvl_{L,M,H}_sum` | วินาทีที่อยู่ในสถานะเร่งกระชาก (ต่ำ/กลาง/สูง) | 1. รวมวินาทีประจำทริป<br>2. ถ้ามีวินาทีที่เกิด จะสร้าง Event `HARSH_ACCEL_L1..L3` (`A0501`–`A0503`) โดยคิด Penalty = วินาที × น้ำหนัก (×1.0, ×3.0, ×10.0) (ไม่คูณ 5) | `driver_trip_histories.harsh_accel_l1, l2, l3`<br>`driver_events` |
| **Driving Events (Harsh Braking)** | `DEM_evt_hb_lvl_{L,M,H}_sum` | วินาทีที่อยู่ในสถานะเบรกกะทันหัน (ต่ำ/กลาง/สูง) | รวมวินาที และสร้าง Event `HARSH_BRAKE_L1..L3` (`A0601`–`A0603`) พร้อมคิด Penalty | `driver_trip_histories.harsh_brake_l1, l2, l3`<br>`driver_events` |
| **Driving Events (Harsh Cornering)** | `DEM_evt_hc_lvl_{L,M,H}_sum` | วินาทีที่อยู่ในสถานะเข้าโค้งรุนแรง (ต่ำ/กลาง/สูง) | รวมวินาที และสร้าง Event `HARSH_CORNER_L1..L3` (`A0701`–`A0703`) พร้อมคิด Penalty | `driver_trip_histories.harsh_corner_l1, l2, l3`<br>`driver_events` |
| **ฟิลด์อื่น ๆ ที่ไม่ได้นำมาสร้าง Event** | `ME_Car_wipers_median`<br>`ME_Car_high_beam_median`<br>`ME_AWS_time_indicator_median` | ตัวบ่งชี้สภาพอากาศ แสงไฟ และทัศนวิสัย | เป็นข้อมูลบริบทสิ่งแวดล้อม ไม่ได้กำหนดเป็น Alert Event ใน Use Case ระยะแรก | *ไม่ได้เก็บลง DB* |
| | `ME_AWS_hw_measurement_mean`<br>`ME_AWS_tsr_level_mean`<br>`ME_TSR_tsr_1_speed_median` | ข้อมูลป้ายจราจรและระยะหน้ารถจาก Mobileye | ข้อมูลซ้ำซ้อนกับ `iDreams_Headway_Map` และ `Speeding_Map` ที่ผ่านการประมวลผลแล้ว | *ไม่ได้เก็บลง DB* |
| | `ME_AWS_fcw_mean`<br>`ME_AWS_pcw_mean`<br>`ME_AWS_pedestrian_dz_mean`<br>`ME_LDW_Map_type_{L,R}_mean` | การเตือนชนด้านหน้า ชนคนเดินถนน และเตือนออกนอกเลน | มีค่าเกิดน้อยมากในตัวอย่าง สามารถเชื่อมเข้ากับตาราง Alert Code ใน Phase ถัดไปได้ | *ยังไม่ได้นำมาคิดใน POC นี้* |
| | `IBI_value_mean` | Inter-Beat Interval อัตราการเต้นหัวใจ | ข้อมูลสรีรวิทยา ไม่ถูกนำมาใช้ใน Use Case ตรวจสอบพฤติกรรมคนขับของ POC | *ไม่ได้เก็บลง DB* |

---

## ส่วนที่ 4: การคำนวณและฟิลด์ที่ได้จากการสังเคราะห์ (Engineered Fields)

ฟิลด์เหล่านี้ไม่ได้มีอยู่ใน CSV ดั้งเดิม แต่เป็นสิ่งที่สร้างขึ้นมาใหม่เพื่อตอบโจทย์ Use Case การติดตามความปลอดภัย:

1. **`penalty_points` (คำนวณระดับทริป)**:
   $$\text{Penalty} = \sum (\text{วินาทีที่เสี่ยงแต่ละระดับ} \times \text{Weight}) + \sum (\text{วินาที Harsh Event} \times \text{Weight})$$
   โดยที่น้ำหนัก $\text{Weight} = \{L1: 1.0, L2: 3.0, L3: 10.0\}$ ยกเว้น Headway / Overtaking / Speeding ระดับ 1 ที่ i-DREAMS ถือเป็นการขับปกติ ($\text{Weight}=0$ และไม่นับเป็น Event)
2. **`risk_score` (คะแนน 0–100)**:
   $$\text{Risk Score} = \min\left(100, 100 \times \frac{\text{Penalty} / \text{ชั่วโมงขับ}}{14,600}\right)$$
   (สเกล $14,600$ คะแนนต่อชั่วโมง ถูกปรับจูนตามความหนาแน่นของเหตุการณ์ในชุดข้อมูล เพื่อให้ค่าเฉลี่ยทริปอยู่ที่ประมาณ 50 คะแนน)
3. **`risk_level`**: จัดกลุ่มตามเกณฑ์ $\ge 65 \rightarrow \text{HIGH}$, $\ge 40 \rightarrow \text{MEDIUM}$, อื่น ๆ $\rightarrow \text{LOW}$
4. **`driver_events` Episode Aggregation**:
   - เนื่องจากข้อมูลดิบเก็บทีละ 60 วินาที หากขับเร็วต่อเนื่อง 5 นาที ข้อมูลจะมี 5 แถว
   - ใน Governed API ได้ใช้ SQL Window Function รวมแถวที่ห่างกัน $\le 90$ วินาที ให้กลายเป็น **1 Episode** และใช้ Level สูงสุดที่ตรวจพบ เพื่อให้รายงานแก่ผู้ใช้เป็นจำนวนครั้งที่แท้จริง
