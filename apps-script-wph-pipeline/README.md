# Wellness Pet Data Pipeline — Google Apps Script MVP

หน้ากาก Web App สำหรับสาธิต Data Pipeline โดยไม่ต้องเปิด Colab ค้างไว้

## สิ่งที่ทำได้

- `wph_mock_batch_generator` สร้าง Mock CSV 18 Entity ลง RAW partition รายวัน
- `wph_raw_to_stg` ตรวจ Header, Required field, Data type, Max length และ Primary key ซ้ำในไฟล์
- `wph_stg_to_supabase` แปลง STG เป็น 7 Dimensions และ 3 Facts แล้ว Upsert เข้า Supabase
- ตรวจไฟล์ก่อนเริ่มงาน (Preflight): จำนวนไฟล์, `_SUCCESS`, ไฟล์หาย และไฟล์ว่าง
- รองรับ `INCREMENTAL` และ `FULL` reprocess โดยยังใช้ Upsert เพื่อไม่สร้างข้อมูลซ้ำ
- เพิ่ม `_batch_id`, `_source_file`, `_ingested_at` ใน STG
- ส่งแถวผิดไป `_quarantine`
- ป้องกันโหลดซ้ำด้วย SHA-256 checksum
- รองรับ Force reload เมื่อไฟล์ต้นทางเปลี่ยน
- Reconcile ราย Entity ด้วย `source - rejected = loaded` พร้อมแสดง Difference
- เก็บ Attempt, Retry, Duration และ Throughput (rows/sec) ราย Entity
- กำหนดเวลารับไฟล์, SLA สูงสุด, จำนวน Retry และอีเมลแจ้งเตือนได้จากหน้า Configuration โดย SLA เวลาไฟล์วัดจากเวลาของไฟล์ต้นทางชุดสุดท้าย
- จำลอง Missing file, Validation error, Transient 503 และ Count mismatch เพื่อสาธิต Error handling
- เก็บ `_batch_manifest.json`, `_stg_manifest.json`, `_SUCCESS` และ Run log
- หน้าเว็บอัปเดตสถานะทีละ Entity ระหว่างรัน
- สวิตช์ Active/Paused ของแต่ละ DAG บันทึกสถานะใน Apps Script Properties
- หน้า Monitoring แสดง Success rate, Loaded/Rejected rows, กราฟแนวโน้มรายวัน, DAG health, Entity health และ Recent alerts
- Monitoring filter และ drill-down จาก DAG ไป Entity พร้อม Average/Median/Last/Maximum task duration
- Airflow-style Task × Run matrix: กด Entity เพื่อดู Task Instance Duration ย้อนหลังราย execution
- หน้า DAG มี Run Explorer แบบ Airflow พร้อม Task × Run matrix และแท็บ Details / Graph / Task Duration
- เปิด DAG แล้วแสดง Run Explorer + Graph เป็นหน้าหลัก; เมื่อกด Run จะสลับไป Current run เพื่อดูสถานะสด
- Pipeline graph แสดง Entity Task Group ครบ 18 nodes พร้อมสถานะและ duration ของแต่ละ Entity
- Monitoring เปิดที่ RAW → STG อัตโนมัติและแสดง Task Duration ของทั้ง 18 Entity พร้อมกันแบบ Airflow พร้อม DAG filter ที่เห็นชัดเจน
- กราฟ Recent Run Volume, Run Duration Trend และ Task Duration Explorer
- Supabase loader เรียง Dimension ก่อน Fact และ rerun ได้โดยไม่สร้างข้อมูลซ้ำ
- Supabase Secret Key (หรือ legacy service_role key) เก็บใน Apps Script Properties และไม่ถูกส่งกลับไปยัง Browser

## โครงสร้าง Google Drive

```text
8102/
├── gcp-dp-core-raw/
│   └── load_date=YYYY-MM-DD/
│       ├── appointments.csv
│       ├── ... 18 entity files
│       ├── _batch_manifest.json
│       └── _SUCCESS
└── gcp-dp-core-stg/
    ├── load_date=YYYY-MM-DD/
    │   ├── appointments.csv
    │   ├── ... 18 entity files
    │   ├── _quarantine/
    │   ├── _stg_manifest.json
    │   └── _SUCCESS
    └── _logs/
```

## วิธีติดตั้งแบบเร็ว

1. เปิด <https://script.google.com> แล้วสร้าง **New project**
2. ตั้งชื่อโปรเจกต์ `Wellness Pet Data Pipeline`
3. สร้างไฟล์ตามรายการนี้ แล้วคัดลอกเนื้อหาจากโฟลเดอร์นี้
   - `Code.gs`
   - `Pipeline.gs`
   - `Operations.gs`
   - `Supabase.gs`
   - `MockData.gs`
   - `Schemas.gs`
   - `Index.html`
4. เปิด Project Settings แล้วเลือก timezone `Asia/Bangkok`
5. เปิดไฟล์ `appsscript.json` ใน Editor และวางค่าจากไฟล์นี้
6. กด **Deploy → New deployment → Web app**
7. แนะนำสำหรับเดโม:
   - Execute as: **Me**
   - Who has access: **Anyone with Google account** หรือเฉพาะกลุ่มเรียน
8. เปิด Web App URL แล้วไปหน้า Configuration
9. วาง Folder URL หรือ Folder ID ของ `gcp-dp-core-raw` และ `gcp-dp-core-stg`
10. เปิด Supabase SQL Editor แล้วรัน `supabase/001_wph_analytics.sql`
11. ในหน้า Configuration ใส่ Supabase Project URL และ Supabase Secret Key (`sb_secret_...`) หรือ legacy service_role key
12. กด **Test access** แล้ว **Save configuration**
13. ในหัวข้อ **Operations & SLA** ตั้งเวลาไฟล์ควรมาถึง, เวลารันสูงสุด, Retry และ Alert email

ครั้งแรก Google จะขอสิทธิ์เข้าถึง Drive, ส่งอีเมล และเรียก Supabase API ให้กดยืนยันด้วยบัญชีเจ้าของโปรเจกต์ หลังแก้ `oauthScopes` ต้อง Deploy เวอร์ชันใหม่และอนุญาตสิทธิ์อีกครั้ง

## ลำดับเดโม

1. เปิด DAG `wph_mock_batch_generator`
2. เลือก Load date แล้วกด **Run DAG**
3. รอทั้ง 18 Entity เป็น Success
4. เปิด DAG `wph_raw_to_stg`
5. เลือก Load date เดิม แล้วกด **Run DAG**
6. ดู Source / Loaded / Rejected rows และตรวจไฟล์ใน STG
7. กดรันซ้ำเพื่อแสดงสถานะ `SKIPPED`
8. เปิด DAG `wph_stg_to_supabase` ด้วย Load date เดิม แล้วกด **Run DAG**
9. ตรวจ 7 Dimensions, 3 Facts และ `wph_pipeline_runs` ใน Supabase Table Editor
10. กดรัน DAG ที่ 3 ซ้ำเพื่อสาธิต idempotent upsert

## ชุดทดสอบสำหรับพรีเซนต์

| Test | วิธีรัน | ผลที่ควรเห็น |
|---|---|---|
| Happy path | Test scenario = `Normal run` | Preflight ผ่าน, ทุก Entity สำเร็จ, Reconciliation = PASSED |
| Incremental rerun | รัน RAW → STG วันที่เดิมซ้ำ | Entity เป็น `SKIPPED` เมื่อ checksum ตรง และไม่เกิดข้อมูลซ้ำ |
| Full reprocess | Load mode = `FULL` | ประมวลผล partition เดิมใหม่ และ Supabase ใช้ Upsert |
| Missing file | Test scenario = `Missing file` | Run หยุดที่ Preflight เป็น `WAITING_SOURCE`, มี Run log และอีเมลแจ้งเตือน |
| Validation | Test scenario = `Validation error` | `customers` ล้มเหลวและ Run จบเป็น FAILED |
| Retry | Test scenario = `Transient 503 + retry` | Task แรก Retry อัตโนมัติ แล้วสำเร็จ พร้อม Retry count |
| Reconciliation | Test scenario = `Count mismatch` | `payments` แสดง Difference และ Reconciliation = FAILED |

SLA จะประเมินเฉพาะการรันแบบ T-1 เพื่อไม่ทำให้การทดสอบย้อนหลังถูกตีความว่าไฟล์มาสาย ส่วน Full load ใน MVP หมายถึง **Full reprocess ของ daily partition ที่เลือก** ไม่ใช่การลบทั้งปลายทางแล้วโหลดใหม่

## หมายเหตุ

- Apps Script จำกัดเวลาประมวลผลต่อคำสั่ง จึงออกแบบให้ Browser เรียกทีละ Entity
- FK และ Business reconciliation ตรวจใน DAG `wph_stg_to_supabase` หลัง Dimension ถูกโหลดแล้ว
- Schema ต้นทางมาจาก `jobs/data-loader/schemas/*.json`
