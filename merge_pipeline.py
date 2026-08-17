"""
ConsultBae Task 1 — Merge pipeline
Ingests source1_naukri_applicants.csv, source2_gig_workers.csv,
source3_cbnexus_contacts.csv into one unified MySQL schema (people +
source_mapping), deduplicating people across files.

Usage:
    python merge_pipeline.py --dry-run          # transform + print, no DB writes
    python merge_pipeline.py                    # actually write to MySQL (needs .env)

Matching rule (deliberately conservative):
    - Exact match on normalized phone -> merge (high confidence)
    - Exact match on normalized email -> merge (high confidence)
    - Fuzzy name match ALONE is never auto-merged. Two different people can
      share a name (verified in this dataset: two "Deepak Nair", two "Arjun
      Mehta" with different phone/email) -> auto-merging on name alone would
      silently combine two different real people. Fuzzy name matches are
      logged as low-confidence candidates for manual review only.
"""
from __future__ import annotations  # allows `str | None` style hints on Python 3.9

import argparse
import os
import re
import sys
import uuid
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

import pandas as pd
from dateutil import parser as dateparser
from rapidfuzz import fuzz

# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

CITY_MAP = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram", "gurugram": "Gurugram", "delhi ncr": "Gurugram",
    "noida": "Noida",
    "new delhi": "Delhi", "delhi": "Delhi",
    "pune": "Pune",
}


def normalize_phone(raw) -> str | None:
    """Strip everything but digits, take last 10 digits (drop 91/0 country/trunk prefix)."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    digits = re.sub(r"\D", "", str(raw))
    if len(digits) < 10:
        return None
    return digits[-10:]


def normalize_email(raw) -> str | None:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    email = str(raw).strip().lower()
    if "@" not in email:
        return None
    return email


def normalize_name(raw) -> str:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return ""
    # collapse "R. Verma" style abbreviations aren't expanded here (can't guess
    # the full first name from an initial) -- title case + strip only
    return re.sub(r"\s+", " ", str(raw)).strip().title()


def normalize_city(raw) -> str | None:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    key = str(raw).strip().lower()
    return CITY_MAP.get(key, str(raw).strip().title())


def normalize_verified(raw) -> int | None:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    val = str(raw).strip().lower()
    if val in ("y", "yes", "verified", "true", "1"):
        return 1
    if val in ("n", "no", "false", "0"):
        return 0
    return None  # unrecognized -> leave null, flag in report


def parse_date_flexible(raw):
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    try:
        return dateparser.parse(str(raw), dayfirst=True).date()
    except (ValueError, OverflowError):
        return None


def normalize_ctc(raw) -> float | None:
    """Some rows are raw rupees (417964), some are lakhs (4.2, 8.3).
    Heuristic: value < 100 is almost certainly lakhs, not rupees."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    val = float(raw)
    if val < 100:
        return round(val * 100_000, 2)
    return val


def normalize_rate_to_hourly(raw) -> float | None:
    """Normalize '1415/hr' and '15k/month' to a single ₹/hr figure.
    Assumes ~160 working hours/month for the month-rate conversion."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    s = str(raw).strip().lower()
    m = re.match(r"([\d.]+)\s*/\s*hr", s)
    if m:
        return round(float(m.group(1)), 2)
    m = re.match(r"([\d.]+)\s*k\s*/\s*month", s)
    if m:
        monthly = float(m.group(1)) * 1000
        return round(monthly / 160, 2)
    return None  # doesn't match either known pattern -> corrupted, handled upstream


# ---------------------------------------------------------------------------
# Source-specific loaders
# ---------------------------------------------------------------------------

def load_source1(path):
    """source1_naukri_applicants.csv"""
    df = pd.read_csv(path)
    df = df.drop_duplicates()  # kills exact full-row duplicates (e.g. Nikhil Chopra x2)

    records = []
    for _, row in df.iterrows():
        records.append({
            "source_file": "naukri_applicants",
            "raw_name": row["Full Name"],
            "raw_phone": row["Phone"],
            "raw_email": row["Email"],
            "name": normalize_name(row["Full Name"]),
            "phone": normalize_phone(row["Phone"]),
            "email": normalize_email(row["Email"]),
            "city": normalize_city(row["City"]),
            "extra": {
                "experience_years": row["Experience (Years)"],
                "current_ctc": normalize_ctc(row["Current CTC"]),
                "applied_date": parse_date_flexible(row["Applied Date"]),
                "skills": row["Skills"],
            },
        })
    return records


def _looks_like_email(s):
    return isinstance(s, str) and "@" in s


def _looks_like_rate(s):
    return isinstance(s, str) and re.match(r"^[\d.]+\s*(/\s*hr|k\s*/\s*month)$", s.strip().lower())


def repair_shifted_row_source2(row):
    """Detects the column-shifted corrupted row (values rotated left by one:
    [skills, email, name, rate, city, status] instead of
    [email, name, rate, city, status, skills]) and un-rotates it."""
    vals = [row["email_id"], row["worker_name"], row["rate"],
            row["location"], row["status"], row["skill_tags"]]
    # heuristic: if email_id doesn't look like an email but worker_name does,
    # and rate doesn't look like a rate pattern -> rotate left by one
    if not _looks_like_email(vals[0]) and _looks_like_email(vals[1]) and not _looks_like_rate(vals[2]):
        rotated = vals[1:] + vals[0:1]
        return dict(zip(["email_id", "worker_name", "rate", "location", "status", "skill_tags"], rotated))
    return row


def load_source2(path):
    """source2_gig_workers.csv"""
    df = pd.read_csv(path)
    df = df.dropna(how="all")  # drop fully blank row

    records = []
    for _, row in df.iterrows():
        row = repair_shifted_row_source2(row)
        records.append({
            "source_file": "gig_workers",
            "raw_name": row["worker_name"],
            "raw_phone": None,  # source2 has no phone column at all
            "raw_email": row["email_id"],
            "name": normalize_name(row["worker_name"]),
            "phone": None,
            "email": normalize_email(row["email_id"]),
            "city": normalize_city(row["location"]),
            "extra": {
                "rate_per_hour": normalize_rate_to_hourly(row["rate"]),
                "status": str(row["status"]).strip().lower() if pd.notna(row["status"]) else None,
                "skill_tags": row["skill_tags"],
            },
        })
    return records


def load_source3(path):
    """source3_cbnexus_contacts.csv"""
    df = pd.read_csv(path)
    # drop the embedded duplicate-header row (literal header values as data)
    df = df[df["Name"].astype(str).str.strip() != "Name"]

    records = []
    for _, row in df.iterrows():
        records.append({
            "source_file": "cbnexus_contacts",
            "raw_name": row["Name"],
            "raw_phone": row["Phone Number"],
            "raw_email": None,  # source3 has no email column at all
            "name": normalize_name(row["Name"]),
            "phone": normalize_phone(row["Phone Number"]),
            "email": None,
            "city": normalize_city(row["City"]),
            "extra": {
                "verified": normalize_verified(row["Verified"]),
                "projects_completed": (
                    int(row["Projects Completed"])
                    if str(row["Projects Completed"]).strip().isdigit() else None
                ),
            },
        })
    return records


# ---------------------------------------------------------------------------
# Matching / merge logic
# ---------------------------------------------------------------------------

class MergeEngine:
    def __init__(self, fuzzy_threshold=88):
        self.people = {}          # master_id -> dict(name, phone, email, city, ...)
        self.phone_index = {}     # normalized phone -> master_id
        self.email_index = {}     # normalized email -> master_id
        self.mapping_rows = []    # audit trail for source_mapping table
        self.fuzzy_threshold = fuzzy_threshold
        self.fuzzy_review_log = []  # name-only matches that were NOT auto-merged

    def _new_person(self, rec):
        mid = str(uuid.uuid4())
        self.people[mid] = {
            "master_id": mid,
            "full_name": rec["name"],
            "phone_normalized": rec["phone"],
            "email_normalized": rec["email"],
            "city": rec["city"],
        }
        if rec["phone"]:
            self.phone_index[rec["phone"]] = mid
        if rec["email"]:
            self.email_index[rec["email"]] = mid
        return mid

    def ingest(self, rec):
        match_method = None
        confidence = None
        master_id = None

        if rec["phone"] and rec["phone"] in self.phone_index:
            master_id = self.phone_index[rec["phone"]]
            match_method = "exact_phone"
            confidence = 1.0
        elif rec["email"] and rec["email"] in self.email_index:
            master_id = self.email_index[rec["email"]]
            match_method = "exact_email"
            confidence = 1.0
        else:
            # check fuzzy name candidates -- log only, never auto-merge
            best_score, best_mid = 0, None
            for mid, person in self.people.items():
                score = fuzz.ratio(rec["name"].lower(), person["full_name"].lower())
                if score > best_score:
                    best_score, best_mid = score, mid
            if best_score >= self.fuzzy_threshold:
                self.fuzzy_review_log.append({
                    "candidate_name": rec["name"],
                    "matched_against": self.people[best_mid]["full_name"],
                    "score": best_score,
                    "source_file": rec["source_file"],
                    "decision": "NOT auto-merged -- no phone/email confirmation",
                })
            master_id = self._new_person(rec)
            match_method = "new_person"
            confidence = None
            # backfill index if this new record has a phone/email another
            # already-seen record lacked
            if rec["phone"]:
                self.phone_index[rec["phone"]] = master_id
            if rec["email"]:
                self.email_index[master_id] = master_id if False else self.email_index.get(rec["email"], master_id)

        # if matched to an existing person, fill in any missing fields
        if match_method in ("exact_phone", "exact_email"):
            person = self.people[master_id]
            if not person["email_normalized"] and rec["email"]:
                person["email_normalized"] = rec["email"]
                self.email_index[rec["email"]] = master_id
            if not person["phone_normalized"] and rec["phone"]:
                person["phone_normalized"] = rec["phone"]
                self.phone_index[rec["phone"]] = master_id
            if not person["city"] and rec["city"]:
                person["city"] = rec["city"]

        self.mapping_rows.append({
            "master_id": master_id,
            "source_file": rec["source_file"],
            "raw_name": rec["raw_name"],
            "raw_phone": rec["raw_phone"],
            "raw_email": rec["raw_email"],
            "match_method": match_method,
            "match_confidence": confidence,
            "extra": rec["extra"],
        })
        return master_id


# ---------------------------------------------------------------------------
# DB writer
# ---------------------------------------------------------------------------

def write_to_mysql(engine: MergeEngine):
    import mysql.connector
    conn = mysql.connector.connect(
        host=os.environ["AIVEN_HOST"],
        port=int(os.environ["AIVEN_PORT"]),
        user=os.environ["AIVEN_USER"],
        password=os.environ["AIVEN_PASSWORD"],
        database=os.environ["AIVEN_DB"],
        ssl_ca="ca.pem",
        ssl_verify_cert=True,
    )
    cur = conn.cursor()

    for person in engine.people.values():
        cur.execute(
            """INSERT INTO people (master_id, full_name, phone_normalized, email_normalized, city)
               VALUES (%s, %s, %s, %s, %s)""",
            (person["master_id"], person["full_name"], person["phone_normalized"],
             person["email_normalized"], person["city"]),
        )

    for m in engine.mapping_rows:
        cur.execute(
            """INSERT INTO source_mapping
               (master_id, source_file, raw_name, raw_phone, raw_email, match_method, match_confidence)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (m["master_id"], m["source_file"], m["raw_name"],
             str(m["raw_phone"]) if m["raw_phone"] is not None else None,
             m["raw_email"], m["match_method"], m["match_confidence"]),
        )

    conn.commit()
    cur.close()
    conn.close()
    print(f"Wrote {len(engine.people)} people, {len(engine.mapping_rows)} source_mapping rows to MySQL.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="transform + print only, no DB writes")
    parser.add_argument("--dir", default=".", help="directory containing the 3 CSVs")
    args = parser.parse_args()

    s1 = load_source1(os.path.join(args.dir, "source1_naukri_applicants.csv"))
    s2 = load_source2(os.path.join(args.dir, "source2_gig_workers.csv"))
    s3 = load_source3(os.path.join(args.dir, "source3_cbnexus_contacts.csv"))

    print(f"Loaded: source1={len(s1)} rows, source2={len(s2)} rows, source3={len(s3)} rows")

    engine = MergeEngine(fuzzy_threshold=88)
    for rec in s1 + s2 + s3:
        engine.ingest(rec)

    print(f"\nResult: {len(engine.people)} unique people from {len(s1)+len(s2)+len(s3)} source rows")
    print(f"Fuzzy name candidates flagged for manual review (NOT auto-merged): {len(engine.fuzzy_review_log)}")
    for entry in engine.fuzzy_review_log:
        print(f"  - {entry}")

    if args.dry_run:
        print("\n--dry-run set: not writing to MySQL. Sample of merged people:")
        for p in list(engine.people.values())[:5]:
            print(" ", p)
    else:
        write_to_mysql(engine)


if __name__ == "__main__":
    sys.exit(main())