"""
ConsultBae Task 3 -- Mini audio collection app.

Two pages:
  /            -- submit form (name, phone, record/upload audio)
  /submissions -- list of all submissions with player + extracted stats

On submit: saves the audio file, extracts duration/sample_rate/bitrate/loudness
(+ a rough noise estimate), finds-or-creates a person in `people` (reusing the
same phone-matching logic as Task 1's merge pipeline), and inserts a row into
`submissions` linking to that person.
"""
from __future__ import annotations

import os
import uuid

import librosa
import numpy as np
import mysql.connector
from flask import Flask, render_template, request, redirect, url_for, send_from_directory
from mutagen import File as MutagenFile
from dotenv import load_dotenv

load_dotenv()

from merge_pipeline import normalize_phone, normalize_name  # reuse Task 1 logic

app = Flask(__name__)
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_EXT = {"wav", "mp3", "m4a", "ogg", "webm"}


def get_db():
    return mysql.connector.connect(
        host=os.environ["AIVEN_HOST"],
        port=int(os.environ["AIVEN_PORT"]),
        user=os.environ["AIVEN_USER"],
        password=os.environ["AIVEN_PASSWORD"],
        database=os.environ["AIVEN_DB"],
        ssl_ca="ca.pem",
        ssl_verify_cert=True,
        use_pure=True,
    )


def extract_audio_features(filepath):
    """Returns (duration_sec, sample_rate_hz, bitrate_kbps, loudness_db, noise_estimate)"""
    y, sr = librosa.load(filepath, sr=None, mono=True)
    duration = librosa.get_duration(y=y, sr=sr)

    # bitrate: prefer mutagen's reported bitrate (accurate for compressed
    # formats); fall back to file_size*8/duration for raw/uncompressed audio
    bitrate_kbps = None
    try:
        m = MutagenFile(filepath)
        if m is not None and hasattr(m, "info") and hasattr(m.info, "bitrate"):
            bitrate_kbps = round(m.info.bitrate / 1000, 1)
    except Exception:
        pass
    if not bitrate_kbps:
        file_size_bits = os.path.getsize(filepath) * 8
        bitrate_kbps = round((file_size_bits / duration) / 1000, 1) if duration > 0 else None

    # loudness in dBFS via RMS
    rms = np.sqrt(np.mean(y ** 2)) if len(y) > 0 else 0
    loudness_db = round(float(20 * np.log10(rms)), 2) if rms > 0 else -100.0

    # bonus: rough noise/quality estimate via spectral flatness
    # (higher flatness ~ more noise-like/less tonal; 0=pure tone, 1=white noise)
    try:
        flatness = librosa.feature.spectral_flatness(y=y)
        noise_estimate = round(float(np.mean(flatness)), 4)
    except Exception:
        noise_estimate = None

    return round(float(duration), 2), int(sr), float(bitrate_kbps) if bitrate_kbps is not None else None, loudness_db, noise_estimate


def find_or_create_person(name, phone):
    """Reuses Task 1's phone-matching logic: exact phone match reuses the
    existing person, otherwise creates a new one."""
    conn = get_db()
    cur = conn.cursor()
    phone_norm = normalize_phone(phone)
    name_norm = normalize_name(name)

    master_id = None
    if phone_norm:
        cur.execute("SELECT master_id FROM people WHERE phone_normalized = %s", (phone_norm,))
        row = cur.fetchone()
        if row:
            master_id = row[0]

    if not master_id:
        master_id = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO people (master_id, full_name, phone_normalized) VALUES (%s, %s, %s)",
            (master_id, name_norm, phone_norm),
        )
        conn.commit()

    cur.close()
    conn.close()
    return master_id


@app.route("/", methods=["GET", "POST"])
def submit():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        audio_file = request.files.get("audio")

        if not name or not phone or not audio_file or audio_file.filename == "":
            return render_template("submit.html", error="Name, phone, and audio are all required.")

        ext = audio_file.filename.rsplit(".", 1)[-1].lower() if "." in audio_file.filename else "webm"
        if ext not in ALLOWED_EXT:
            ext = "webm"  # browser MediaRecorder blobs often arrive without a proper extension

        filename = f"{uuid.uuid4()}.{ext}"
        filepath = os.path.join(UPLOAD_DIR, filename)
        audio_file.save(filepath)

        try:
            duration, sr, bitrate, loudness, noise = extract_audio_features(filepath)
        except Exception as e:
            return render_template("submit.html", error=f"Could not process audio: {e}")

        master_id = find_or_create_person(name, phone)

        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO submissions
               (master_id, audio_filepath, duration_sec, sample_rate_hz, bitrate_kbps, loudness_db, noise_estimate)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (master_id, filename, duration, sr, bitrate, loudness, noise),
        )
        conn.commit()
        cur.close()
        conn.close()

        return redirect(url_for("submissions"))

    return render_template("submit.html")


@app.route("/submissions")
def submissions():
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute(
        """SELECT s.id, p.full_name, p.phone_normalized, s.audio_filepath,
                  s.duration_sec, s.sample_rate_hz, s.bitrate_kbps, s.loudness_db,
                  s.noise_estimate, s.submitted_at
           FROM submissions s
           JOIN people p ON s.master_id = p.master_id
           ORDER BY s.submitted_at DESC"""
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return render_template("submissions.html", submissions=rows)


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)


if __name__ == "__main__":
    app.run(debug=True, port=5000)
