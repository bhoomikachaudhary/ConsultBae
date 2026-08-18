# ConsultBae AI Automation Assignment

## Overview
Merges 3 inconsistent CSV sources into one MySQL database with matching
logic, an n8n automation that classifies people's skills via an LLM, and a
Flask app for collecting and analyzing audio submissions.

## Stack
- **Database**: MySQL (Aiven, free tier)
- **Merge pipeline / backfill**: Python (pandas, rapidfuzz, dateutil)
- **Automation**: n8n Cloud + Google Gemini
- **Audio app**: Flask + librosa + ffmpeg

## Setup

### 1. Clone and install dependencies
```bash
git clone https://github.com/bhoomikachaudhary/ConsultBae.git
cd ConsultBae
pip install pandas rapidfuzz python-dateutil mysql-connector-python python-dotenv flask librosa mutagen soundfile numpy
```

### 2. Install ffmpeg
Required for the audio app to decode browser-recorded `.webm` files.
- Windows: `winget install ffmpeg`, then restart your terminal
- Verify: `ffmpeg -version`

### 3. Set up the database
Create a MySQL instance (e.g. on Aiven's free tier). Download its CA
certificate and save it as `ca.pem` in the project root.

Create a `.env` file in the project root (never commit this):
```
AIVEN_HOST=your-host.aivencloud.com
AIVEN_PORT=your-port
AIVEN_USER=avnadmin
AIVEN_PASSWORD=your-password
AIVEN_DB=defaultdb
```

Run the schema (via any MySQL client connected to your instance):
```sql
CREATE TABLE people (
    master_id       VARCHAR(36) PRIMARY KEY,
    full_name       VARCHAR(255),
    phone_normalized VARCHAR(20),
    email_normalized VARCHAR(255),
    city            VARCHAR(100),
    skill_category  VARCHAR(50) DEFAULT NULL,
    skills_text     VARCHAR(500),
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uniq_phone (phone_normalized),
    UNIQUE KEY uniq_email (email_normalized)
);

CREATE TABLE source_mapping (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    master_id       VARCHAR(36),
    source_file     VARCHAR(50),
    source_row_id   VARCHAR(100),
    raw_name        VARCHAR(255),
    raw_phone       VARCHAR(50),
    raw_email       VARCHAR(255),
    match_method    VARCHAR(20),
    match_confidence FLOAT,
    FOREIGN KEY (master_id) REFERENCES people(master_id)
);

CREATE TABLE submissions (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    master_id       VARCHAR(36),
    audio_filepath  VARCHAR(255),
    duration_sec    FLOAT,
    sample_rate_hz  INT,
    bitrate_kbps    INT,
    loudness_db     FLOAT,
    noise_estimate  FLOAT DEFAULT NULL,
    submitted_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (master_id) REFERENCES people(master_id)
);
```

### 4. Run Task 1 — merge the 3 source CSVs
```bash
python merge_pipeline.py --dry-run   # preview without writing
python merge_pipeline.py             # writes to MySQL
```

### 5. Backfill skills text (needed before Task 2's tagging flow)
```bash
python backfill_skills.py --dry-run
python backfill_skills.py
```

### 6. Task 2 — n8n automation
Import `Automation/skill_tagging_flow.json` into n8n (Cloud or
self-hosted). Add:
- A MySQL credential pointing at the same database (paste `ca.pem`'s
  contents into the CA certificate field)
- A Google Gemini API credential (aistudio.google.com)

Run the workflow manually from the n8n editor — it reads people with
`skills_text` set but no `skill_category`, classifies each via Gemini,
and writes the result back.

### 7. Task 3 — run the audio app
```bash
python app.py
```
Visit `http://127.0.0.1:5000` to submit a recording (mic or file
upload), and `http://127.0.0.1:5000/submissions` to view all
submissions with playback and extracted audio stats.

## Data Issues Report (Task 4)
See [`data_issues_report.md`](data_issues_report.md) — documents all 12
data quality problems found across the 3 source files (inconsistent
phone/date formats, a corrupted/column-shifted row, an embedded header
row, same-name-different-people traps, and a structural gap where two
sources share no common identifying field) and how the pipeline handles
each.

## Stretch: Scaling to 5,000 Workers (Task 5)
See [`task5_stretch.md`](task5_stretch.md).

## Stuck Log

**1. Aiven MySQL SSL connection setup**
Getting both the DB client and the Python script to connect to Aiven
kept failing until I understood the CA certificate needs to be saved as
an actual `.pem` file on disk and referenced by path
(`ssl_ca="ca.pem"`), not pasted as text into a config field (that
distinction only matters for local clients — n8n Cloud, by contrast,
needed the cert's actual text content pasted in, since it has no access
to my local disk).

**2. Tables silently not created — DB extension swallowing errors**
Ran all three `CREATE TABLE` statements together in a query editor.
`people` and `submissions` were created but `source_mapping` wasn't —
no error shown. Root cause: `people` already existed from a prior run,
so the batch failed silently at that first "table already exists" error
and stopped executing everything after it, with no visible feedback.
Fixed by running each `CREATE TABLE` individually and verifying with
`SELECT table_name FROM information_schema.tables WHERE
table_schema='defaultdb';` after each one instead of trusting the UI.

**3. Aiven free-tier service rebuild mid-development**
Partway through building Task 3, every DB connection attempt started
failing with "connection refused" — after ruling out my own code (DNS
resolution, firewall rules, hosts file, Winsock, ffmpeg), I checked the
Aiven console directly and found the service status had changed to
"Rebuilding." Free-tier services can enter this state unprompted; there
was nothing to fix on my end except wait for it to finish, then update a
stale hosts-file entry pointing at the pre-rebuild IP. This directly
informed my Task 5 answer — a single free-tier DB instance is a real
single point of failure at any meaningful scale.

**4. n8n hit Gemini's free-tier rate limit, twice, two different ways**
First hit a per-minute limit (5 requests/min on `gemini-3-flash-preview`)
— fixed by restructuring the workflow with a Loop Over Items + Wait node
to throttle one request at a time instead of firing all 55 at once.
Then hit a separate **daily** quota that no amount of added delay could
fix, since it's a 24-hour cap, not a spacing issue (confirmed by testing
at 40-second delays with no change in outcome). Given the deadline, I
verified the pipeline was correct on the items that did succeed
end-to-end (visible in the DB) rather than waiting out the reset — this
is also reflected in Task 5's stretch answer around third-party API
limits at scale.

**5. NumPy float32 rejected by the MySQL connector**
Audio processing completed successfully, but the database write failed
with `Python 'float32' cannot be converted to a MySQL type`. librosa and
numpy return `numpy.float32`/`numpy.int64` values, which
`mysql-connector-python` doesn't accept directly. Fixed by explicitly
casting every extracted audio feature to native Python `float`/`int`
before inserting.

## Repo structure
```
merge_pipeline.py       -- Task 1
backfill_skills.py      -- populates skills_text used by Task 2
Automation/
  skill_tagging_flow.json  -- Task 2 (n8n workflow export)
app.py                  -- Task 3 (Flask audio app)
Templates/
  submit.html
  submissions.html
data_issues_report.md   -- Task 4
task5_stretch.md        -- Task 5
```
