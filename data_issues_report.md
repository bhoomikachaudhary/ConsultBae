# Data Issues Report — Task 4

Findings from `source1_naukri_applicants.csv` (42 rows), `source2_gig_workers.csv`
(32 rows), `source3_cbnexus_contacts.csv` (32 rows).

## 1. Phone number format inconsistency
Formats seen: 10-digit (`9000000254`), `91`-prefixed 12-digit (`919000000254`),
and `+91-` with a dash (`+91-9000000131`). **Fix:** strip all non-digit
characters, keep the last 10 digits.

## 2. Same person, name written differently + duplicate email
Source1 rows 23 and 29: "R. Verma" and "Rohit Verma" share the same email
and phone. **Fix:** matched on email, kept the fuller name ("Rohit Verma").

## 3. Exact full-row duplicate
Source1 rows 25 and 35: identical "Nikhil Chopra" row (same name, phone,
email, all fields) appears twice. **Fix:** dropped via `drop_duplicates()`
before matching.

## 4. Fully blank row
Source2 row 10 is entirely empty. **Fix:** dropped with `dropna(how="all")`.

## 5. Column-shifted / corrupted row
Source2 row 18 ("Isha Chopra"): values are rotated one column to the left —
skills text sits in the `email_id` column, the real email sits in
`worker_name`, the name sits in `rate`, etc. **Fix:** detected via pattern
mismatch (the "email" doesn't contain `@`, the "rate" doesn't match a
rate pattern) and reconstructed by rotating the row back into place.

## 6. Inconsistent categorical casing
`status` in Source2: `Active` / `active` / `ACTIVE` / `paused` /
`Inactive`. `Verified` in Source3: `Y` / `yes` / `Yes` / `Verified` /
`No` / `N`. **Fix:** normalized to lowercase / boolean.

## 7. Mixed units — compensation
Source1 `Current CTC`: some rows are raw rupees (`417964`), others are in
lakhs (`4.2`, `8.3`) — same column, two units. **Fix:** heuristic — values
under 100 are treated as lakhs and multiplied by 100,000.

Source2 `rate`: mixed `/hr` and `k/month`. **Fix:** normalized everything
to ₹/hour (month rate ÷ ~160 working hours).

## 8. City name variants
`Bengaluru`/`Bangalore`, `Gurgaon`/`Gurugram`/`Delhi NCR`,
`New Delhi`/`Delhi`, plus stray whitespace (`"Noida "`) and inconsistent
casing across all three files. **Fix:** canonical city mapping dict.

## 9. Inconsistent date formats
Source1 `Applied Date` mixes `DD-MM-YYYY`, `YYYY-MM-DD`, `D Mon YYYY`, and
`MM/DD/YYYY` in the same column. **Fix:** parsed with `dateutil` (dayfirst
inference), falls back to `None` for anything unparseable — none were, in
practice.

## 10. Embedded duplicate header row
Source3 row 14 literally contains the header values (`Name`,
`Phone Number`, `City`, `Verified`, `Projects Completed`) as a data row —
likely a copy-paste or export artifact. **Fix:** detected and dropped.

## 11. Same name, genuinely different people (the trap)
Two "Deepak Nair" records in Source2 with different emails/phone numbers.
Two "Arjun Mehta" records in Source3 with different phone numbers. If
matching were done on name alone, these would incorrectly merge into one
person. **Fix:** the pipeline never auto-merges on a name match alone —
only exact phone or exact email triggers a merge. Fuzzy name matches
without a confirming phone/email are logged separately for manual review,
never merged automatically.

## 12. Structural gap — no common field between Source2 and Source3
Source2 has email but no phone column; Source3 has phone but no email
column. A person appearing in *both* Source2 and Source3 but *not*
Source1 has no field in common between those two records — not even a
fuzzy-matchable one with confirmation. Example: "Divya Chopra" appears in
both files with a 100% name match but nothing to confirm it's the same
person. These are left unmerged rather than guessed at, and logged as
manual-review candidates.

**Result:** 103 raw source rows → 60 unique people after merging, with
7 same-name candidates deliberately left unmerged due to lack of
confirming identifiers (see Issue #11 and #12).
