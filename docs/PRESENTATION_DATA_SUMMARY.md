# Presentation: Data Transformation & Architecture POC (i-Dreams Dataset)

> **หัวข้อ**: จาก Raw Data i-Dreams สู่ฐานข้อมูล Driver Safety Chatbot (POC)  
> **โฟลเดอร์โครงการ**: `work-space/chatbot-with-idream`  
> **ไฟล์สไลด์/สรุปนำเสนอ**: `docs/PRESENTATION_DATA_SUMMARY.md`

---

## 1. ข้อมูลปัจจุบันคืออะไร? (What is Current Data?)

### ข้อมูลดิบ (`data-sample/i-Dreams/i-Dream-Sample_dataset.csv`)
* **โครงสร้าง**: ตาราง Flat CSV ขนาด **52,770 แถว $\times$ 135 คอลัมน์**
* **ความละเอียด (Granularity)**: บันทึกข้อมูลทีละ **60 วินาที (1 แถว = 1 นาที)** ของการขับขี่
* **ปริมาณ Entity**:
  * **ทริป (Trips)**: 652 ทริป
  * **คนขับ (Drivers)**: 10 UUIDs (รถบรรทุก Truck ทั้งหมด)
  * **รถ (Vehicles)**: 8 UUIDs
  * **ช่วงเวลาดั้งเดิม**: กันยายน 2021 – พฤษภาคม 2022 (กระจายอยู่ใน 52 วันที่มีการขับจริง)

### ข้อจำกัดของข้อมูลดิบ (Pain Points / Missing Elements)
1. **ไม่มีข้อมูลตัวตนจริง (No Identity Profiles)**: มีเพียงรหัสสุ่มนิรนาม เช่น `gKuZ82uoZzd...` ไม่มีชื่อคนขับ ทะเบียนรถ หรือประวัติโปรไฟล์
2. **ข้อมูลเวลาเป็นอดีต (Outdated Timestamps)**: บันทึกในปี 2021–2022 หากทดสอบถามคำถามแบบ Real-world เช่น *"ขอข้อมูล 7 วันล่าสุด"* หรือ *"ขอข้อมูลวันนี้"* จะไม่พบผลลัพธ์
3. **ไม่มี Alert Code สำเร็จรูป**: ข้อมูลเก็บเป็นค่าวินาทีสะสม (เช่น วินาทีที่ขับเร็วใน 1 นาที) ไม่มีรหัสเหตุการณ์มาตรฐานแบบ Edge Box (เช่น `A0005`)
4. **ยังไม่มีการประเมินความเสี่ยง (No Risk Score)**: มีตัวเลขดิบหลายมิติ แต่ยังไม่มีตัวชี้วัดความปลอดภัยรวมระดับทริป/คนขับ

---

## 2. แผนงานและการนำข้อมูลมาใช้ (Our Plan & How We Use That Data)

### แนวคิดการออกแบบสถาปัตยกรรม (Architecture Concept)
เราเลือก **ไม่สร้างตารางโปรไฟล์คนขับแยกต่างหาก** (เนื่องจากไม่มีข้อมูลส่วนตัวดั้งเดิม) แต่สร้างฐานข้อมูลจำลองแบบ **Driver-Trip Focused Database** แบ่งออกเป็น 2 ตารางหลักที่สัมพันธ์กัน:

```
                    ┌──────────────────────────────────────────────┐
                    │       Raw i-Dreams CSV (52,770 rows)         │
                    └──────────────────────┬───────────────────────┘
                                           │ Data Transformation Script
                                           ▼
          ┌────────────────────────────────┬────────────────────────────────┐
          │                                                                 │
          ▼ 1 แถว = 1 ทริป                                                   ▼ 1 แถว = 1 หน้าต่างที่เกิดเหตุ
┌─────────────────────────────────────┐                  ┌─────────────────────────────────────┐
│    driver_trip_histories (652 rows)  │                  │      driver_events (119,397 rows)   │
├─────────────────────────────────────┤                  ├─────────────────────────────────────┤
│ • trip_id (PK)                      │◄─── Foreign Key ───│ • event_id (PK), trip_id (FK)       │
│ • driver_id / driver_name (ไทย)     │                  │ • alert_code (เช่น SPEEDING_L2)     │
│ • vehicle_no / license_plate (ไทย)   │                  │ • alert_no (เช่น A0302)             │
│ • trip_start / trip_end (เวลาใหม่)   │                  │ • occurred_at (Timestamp)           │
│ • duration_s / distance_km          │                  │ • level (1=เตือน, 2=อันตราย, 3=วิกฤต)│
│ • penalty_points / risk_score (0-100)│                  │ • occurrences / duration_s          │
└─────────────────────────────────────┘                  └─────────────────────────────────────┘
```

1. **`driver_trip_histories`**: สำหรับดูภาพรวมทริป, สถิติสะสม, คำนวณ Risk Score, และจัดอันดับ Leaderboard
2. **`driver_events`**: สำหรับค้นหา Log เหตุการณ์ย่อย, ประวัติการเตือน (Warnings), และนำมาเรียงร้อยเป็นเส้นเวลา (Trip Timeline)

---

## 3. Use Case ของเราคืออะไร? (What is Our Use Case?)

เราคัดเลือกและเชื่อมโยงข้อมูลเข้ากับ **5 Use Case หลัก** ของ Driver Monitoring Chatbot:

| รหัส Use Case | ชื่อฟังก์ชัน | คำถามตัวอย่างของผู้ใช้ | ตารางที่ Query | สิ่งที่ Chatbot นำเสนอ (UI Component) |
|---|---|---|---|---|
| **UC-01** | **Driver Risk Score** | *"รายงาน risk score ของทะเบียน 1ฉอ-7924 ใน 52 วันล่าสุด"* | `driver_trip_histories` | การ์ดคะแนนเสี่ยง (0–100), ระดับความเสี่ยง (LOW/MED/HIGH), กราฟแท่งคะแนนรายวัน, และเปรียบเทียบแนวโน้มกับช่วงก่อนหน้า |
| **UC-02** | **Warning History** | *"หาประวัติการเตือนของทะเบียน 1ฉอ-7924 ใน 3 วันที่ผ่านมา"* | `driver_events` (Level $\ge 2$) | รายการการ์ดแจ้งเตือนเฉพาะระดับ **อันตราย/วิกฤต** เรียงใหม่สุดก่อน แยกสีแดง-ส้ม |
| **UC-03** | **AI Event Log** | *"ทะเบียน 1ฉอ-7924 ขับเร็วเกินกำหนดกี่ครั้งใน 7 วันที่ผ่านมา"* | `driver_events` (Level $\ge 1$) | ตัวเลขสรุปจำนวนครั้ง, ตารางแจกแจงประเภทเหตุการณ์ที่พบบ่อย, และ Timeline ย่อย |
| **UC-04** | **Driver Leaderboard** | *"คนขับ 5 อันดับที่มีความเสี่ยงสูงสุดใน 52 วันล่าสุด"* | `driver_trip_histories` (Group by Driver) | ตารางจัดอันดับคนขับที่มีคะแนนเสี่ยงสูงสุด 5 อันดับแรก พร้อมจำนวนทริป และ Progress Bar |
| **UC-05** | **Trip Timeline** | *"ขอดูรายละเอียดทริปวันที่ 12 ต.ค. ของทะเบียน 1ฉอ-7924 เรียงตามเวลา"* | สองตาราง Join กัน | ไทม์ไลน์สรุปทุกทริปในวันนั้น พร้อมจุดเกิดเหตุการณ์อันตรายเรียงตามลำดับเวลาตั้งแต่ต้นจนจบทริป |

---

## 4. สคริปต์สร้างข้อมูลทำอะไรบ้าง? (What is the Generated Script?)

สคริปต์หลัก **`scripts/generate_data.py`** ทำหน้าที่เป็น Data Pipeline อัตโนมัติใน 5 ขั้นตอน:

```
[1/5] Clean & Load Sample CSV
  ├── ตัดคอลัมน์ขยะ Unnamed 50 คอลัมน์ และคอลัมน์คั่น check ทิ้ง
  └── ดึงเฉพาะคอลัมน์ตัวชี้วัดความปลอดภัย (Headway, Overtaking, Speeding, Fatigue, Harsh Events)
  
[2/5] Time Re-basing (Compress Mode 52 วัน)
  ├── นำ 52 วันที่มีการขับจริงในอดีต มาแมปเข้าสู่ช่วง 52 วันปฏิทินย้อนหลัง
  ├── ขยับเวลาให้ทริปสุดท้ายจบที่ "วันนี้" (2026-10-12) เพื่อให้ทดสอบถามข้อมูลปัจจุบันได้จริง
  └── รักษาเวลาขับขี่ในรอบวัน (Time of day) และขยับทริปไม่ให้คนขับคนเดียวกันขับซ้อนเวลากัน

[3/5] Deterministic Identity Mapping
  ├── vehicle_uuid_ (8 คัน)  ──► ป้ายทะเบียนรถบรรทุกไทย (เช่น 1ฉอ-7924, 9คว-7912)
  └── driver_uuid_  (10 คน)  ──► รหัส D001–D010 และชื่อ-นามสกุลไทย (เช่น สมศักดิ์ มั่นคง)

[4/5] Risk Scoring Engine
  ├── คำนวณโทษ: Penalty = (วินาทีเสี่ยง × น้ำหนัก Level) + (Harsh Count × 5s × น้ำหนัก Level)
  ├── ถ่วงน้ำหนัก Level: Level 1 (×1.0), Level 2 (×3.0), Level 3 (×10.0)
  └── คำนวณ Risk Score = min(100, 100 × (Penalty / ชั่วโมงขับ) / 60,000)

[5/5] Export Target Datasets
  ├── driver_trip_histories.csv (652 ทริป)
  ├── driver_events.csv (119,397 เหตุการณ์)
  └── alert_codes.csv (พจนานุกรม 21 รหัสเหตุการณ์มาตรฐาน)
```

---

## 5. ข้อมูลหน้าตาเป็นอย่างไรตอนนี้ & นำไปใช้ประโยชน์อย่างไร? (What Data Looks Like Now & How It Can Be Used)

### 5.1 ตัวอย่างข้อมูลจริงหลังแปลงรูป (Sample Output)

#### ตาราง `driver_trip_histories` (ภาพรวมทริป)
| trip_id | driver_name | license_plate | trip_start | duration_min | distance_km | risk_score | risk_level |
|---|---|---|---|---|---|---|---|
| `seHer9jAj...` | กิตติพงษ์ แก้วมณี | 7ญม-5557 | 2026-10-12 01:25 | 37 นาที | 21.8 km | **48.2** | `MEDIUM` |
| `aB8k2xLm...` | สมศักดิ์ มั่นคง | 9คว-7912 | 2026-10-11 14:10 | 115 นาที | 78.4 km | **73.1** | `HIGH` |

#### ตาราง `driver_events` (ประวัติเหตุการณ์ย่อย)
| event_id | license_plate | occurred_at | alert_code | alert_no | severity | คำอธิบาย |
|---|---|---|---|---|---|---|
| `1042` | 1ฉอ-7924 | 2026-10-12 04:15 | `SPEEDING_L3` | `A0303` | **HIGH** | ขับเร็วเกินกำหนด (วิกฤต) |
| `1043` | 1ฉอ-7924 | 2026-10-12 04:18 | `FATIGUE_L2` | `A0402` | **MEDIUM** | ง่วง/อ่อนล้า (อันตราย) |
| `1044` | 9คว-7912 | 2026-10-12 05:02 | `HARSH_BRAKE_L3` | `A0603` | **HIGH** | เบรกกะทันหัน (วิกฤต) |

### 5.2 การนำไปใช้งานจริง (How It Can Be Used)
1. **Governed API Integration**:
   - บอทไม่ต่อกับ DB ตรง ๆ แต่ส่ง Parameter ผ่าน Governed API (ตรวจ RBAC, ป้องกัน SQL Injection, แปลงช่วงเวลาไทย, และคุม Safety Limit $\le 20$ แถว)
2. **Context Memory ข้ามคำถาม**:
   - เมื่อถาม Leaderboard (UC-04) ระบบบันทึกคนขับอันดับ 1 ไว้ใน State Checkpointer ทำให้ผู้ใช้ถามต่อเนื่องได้ทันที เช่น *"อันดับ 1 มีปัญหาอะไรบ้าง"* โดยไม่ต้องพิมพ์ชื่อซ้ำ
3. **Smart Aggregation (Episode Merging)**:
   - ป้องกันไม่ให้การขับเร็ว 5 นาทีติดต่อกันถูกนับเป็น 5 ครั้ง ด้วยการทำ Gap-and-islands Query รวมวินาทีที่ติดกันเป็น 1 Episode แสดงจำนวนครั้งที่สมจริงบน Dashboard

---

## 6. สรุปคุณค่าของงาน (Value Delivered)

* **ความพร้อมใช้งาน (Ready for POC)**: แปลงข้อมูลดิบจากสภาวะวิจัย (Anonymous/Old Timestamps) ให้กลายเป็นฐานข้อมูล Fleet Management ภาษาไทยที่ทันสมัยและสมจริง
* **รองรับการต่อยอด (Production-Ready Architecture)**: โครงสร้างตารางและ Tool Interface สอดคล้องกับสถาปัตยกรรม Governed API สามารถสลับจาก Mock LLM เป็น LLM จริง (เช่น Gemini API) และเชื่อมต่อกับ Next.js Dashboard ได้ทันทีโดยไม่ต้องแก้ไข Database Schema อีก
