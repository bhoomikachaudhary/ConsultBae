"""
Backfill script -- adds a skills_text column to `people` (if not already there)
and populates it by re-reading source1 (Skills) and source2 (skill_tags),
matching back to existing people rows by normalized phone/email.

Run this AFTER merge_pipeline.py has already populated the `people` table.

Usage:
    python backfill_skills.py --dry-run
    python backfill_skills.py
"""
from __future__ import annotations

import argparse
import os
import sys

import pandas as pd
from dotenv import load_dotenv
load_dotenv()

# reuse the same normalization logic as the merge pipeline
from merge_pipeline import normalize_phone, normalize_email


def load_skill_map(source_dir="."):
    """Returns two dicts: phone -> skills_text, email -> skills_text"""
    by_phone, by_email = {}, {}

    df1 = pd.read_csv(os.path.join(source_dir, "source1_naukri_applicants.csv"))
    for _, row in df1.iterrows():
        phone = normalize_phone(row["Phone"])
        email = normalize_email(row["Email"])
        skills = str(row["Skills"]).strip()
        if phone:
            by_phone[phone] = skills
        if email:
            by_email[email] = skills

    df2 = pd.read_csv(os.path.join(source_dir, "source2_gig_workers.csv"))
    df2 = df2.dropna(how="all")
    for _, row in df2.iterrows():
        email = normalize_email(row.get("email_id"))
        skills = row.get("skill_tags")
        if email and pd.notna(skills):
            # if source1 already had skills for this email, append rather than overwrite
            existing = by_email.get(email)
            by_email[email] = f"{existing}, {skills}" if existing else str(skills).strip()

    return by_phone, by_email


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--dir", default=".")
    args = parser.parse_args()

    by_phone, by_email = load_skill_map(args.dir)
    print(f"Built skill map: {len(by_phone)} by phone, {len(by_email)} by email")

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

    # ensure column exists
    cur.execute("SHOW COLUMNS FROM people LIKE 'skills_text'")
    if not cur.fetchone():
        print("Adding skills_text column to people table...")
        if not args.dry_run:
            cur.execute("ALTER TABLE people ADD COLUMN skills_text VARCHAR(500)")
            conn.commit()
        else:
            print("(--dry-run: would ALTER TABLE here)")

    cur.execute("SELECT master_id, phone_normalized, email_normalized, full_name FROM people")
    people = cur.fetchall()

    updated, unmatched = 0, []
    for master_id, phone, email, name in people:
        skills = None
        if phone and phone in by_phone:
            skills = by_phone[phone]
        elif email and email in by_email:
            skills = by_email[email]

        if skills:
            if args.dry_run:
                print(f"  would update {name} ({master_id[:8]}...) -> {skills[:60]}")
            else:
                cur.execute(
                    "UPDATE people SET skills_text = %s WHERE master_id = %s",
                    (skills[:500], master_id),
                )
            updated += 1
        else:
            unmatched.append(name)

    if not args.dry_run:
        conn.commit()

    print(f"\n{'Would update' if args.dry_run else 'Updated'}: {updated} / {len(people)} people")
    if unmatched:
        print(f"No skills data found for {len(unmatched)} people (likely source3-only, which has no skills column): {unmatched}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
