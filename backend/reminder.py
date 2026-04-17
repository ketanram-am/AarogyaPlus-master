"""
reminder.py - SQLite medicine reminder scheduler
Drives: /api/reminders, /api/taken, /api/followup
"""

import re
import threading
import time
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import schedule

# -----------------------------------------------------------------------------
# DATABASE SETUP
# -----------------------------------------------------------------------------

DB_PATH = Path(__file__).parent / "aarogya.db"

def get_db():
    # Adding timeout and WAL mode prevents "database is locked" during concurrent API requests.
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15.0)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.execute('''CREATE TABLE IF NOT EXISTS medicines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        medicine_name TEXT,
        dosage TEXT,
        schedule TEXT,
        duration TEXT,
        food_instruction TEXT,
        purpose TEXT,
        image_url TEXT,
        end_date TEXT
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS doses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT,
        time TEXT,
        medicine_name TEXT,
        slot TEXT,
        food_instruction TEXT,
        taken BOOLEAN DEFAULT 0,
        image_url TEXT,
        missed_count INTEGER DEFAULT 0
    )''')
    conn.commit()
    conn.close()

init_db()


# -----------------------------------------------------------------------------
# CONFIG
# -----------------------------------------------------------------------------

# Maps "M-A-N" notation to (morning, afternoon, night) boolean tuple
SCHEDULE_MAP: dict[str, tuple[bool, bool, bool]] = {
    "1-0-0": (True,  False, False),
    "0-1-0": (False, True,  False),
    "0-0-1": (False, False, True),
    "1-1-0": (True,  True,  False),
    "1-0-1": (True,  False, True),
    "0-1-1": (False, True,  True),
    "1-1-1": (True,  True,  True),
}

DOSE_TIMES = {
    "morning":   "08:00",
    "afternoon": "14:00",
    "night":     "21:00",
}

# -----------------------------------------------------------------------------
# HARDCODED MEDICINE IMAGES
# -----------------------------------------------------------------------------

def get_image_url(name: str) -> str:
    n = name.lower()
    if "dolo" in n or "paracetamol" in n or "crocin" in n:
        return "https://images.unsplash.com/photo-1584308666744-24d5c474f2ae?w=300&q=80" # Tablets
    if "syrup" in n or "benadryl" in n or "cough" in n:
        return "https://images.unsplash.com/photo-1607616117961-0b5c1fb98115?w=300&q=80" # Syrup bottle
    if "capsule" in n or "amoxicillin" in n or "antibiotic" in n:
        return "https://images.unsplash.com/photo-1628771065518-0d82f1938462?w=300&q=80" # Capsules
    if "drop" in n or "eye" in n:
        return "https://images.unsplash.com/photo-1588661649235-8669e4a3a604?w=300&q=80" # Drops
    # Fallback to general generic pill image
    return "https://images.unsplash.com/photo-1584308666744-24d5c474f2ae?w=300&q=80"

# -----------------------------------------------------------------------------
# TTS (optional - degrades gracefully if pyttsx3 not installed)
# -----------------------------------------------------------------------------

try:
    import pyttsx3
    _tts_engine = pyttsx3.init()

    def speak(text: str) -> None:
        print(f"AUDIO {text}")
        try:
            _tts_engine.say(text)
            _tts_engine.runAndWait()
        except Exception:
            pass

except Exception:
    def speak(text: str) -> None:  # type: ignore[misc]
        print(f"AUDIO (TTS unavailable) {text}")


# -----------------------------------------------------------------------------
# GLOBAL STATE
# -----------------------------------------------------------------------------

_SCHEDULER_STARTED: bool           = False
_LOCK = threading.Lock()


# -----------------------------------------------------------------------------
# DATA MODEL
# -----------------------------------------------------------------------------

@dataclass
class Medicine:
    medicine_name: str
    dosage: str
    schedule: str
    duration: str
    food_instruction: str
    purpose: str = ""

    # derived
    num_days: int          = field(init=False)
    slots: tuple           = field(init=False)

    def __post_init__(self):
        self.num_days = self._parse_duration()
        self.slots    = SCHEDULE_MAP.get(self.schedule.strip(), (True, False, True))

    def _parse_duration(self) -> int:
        match = re.search(r"\d+", self.duration or "")
        return int(match.group()) if match else 1


# -----------------------------------------------------------------------------
# PUBLIC: INITIALIZE
# -----------------------------------------------------------------------------

def initialize(meds_json: list[dict]) -> None:
    """
    Called after a prescription scan.
    Builds the daily schedule, saves to DB, and starts background scheduler.
    """
    global _SCHEDULER_STARTED

    with _LOCK:
        conn = get_db()
        today = date.today()

        # Overwrite previous for simple hackathon showcase
        conn.execute('DELETE FROM medicines')
        conn.execute('DELETE FROM doses')

        medicines = [Medicine(**{k: v for k, v in m.items() if k in Medicine.__dataclass_fields__})
                     for m in meds_json]

        for med in medicines:
            end_dt = today + timedelta(days=med.num_days - 1)
            img = get_image_url(med.medicine_name)
            
            conn.execute('''
                INSERT INTO medicines (medicine_name, dosage, schedule, duration, food_instruction, purpose, image_url, end_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (med.medicine_name, med.dosage, med.schedule, med.duration, med.food_instruction, med.purpose, img, str(end_dt)))

            for d in range(med.num_days):
                day = today + timedelta(days=d)
                day_str = str(day)
                
                for slot_name, active in zip(["morning", "afternoon", "night"], med.slots):
                    if active:
                        conn.execute('''
                            INSERT INTO doses (date, time, medicine_name, slot, food_instruction, taken, image_url, missed_count)
                            VALUES (?, ?, ?, ?, ?, 0, ?, 0)
                        ''', (day_str, DOSE_TIMES[slot_name], med.medicine_name, slot_name.capitalize(), med.food_instruction, img))
        
        conn.commit()
        conn.close()

    _start_scheduler()


# -----------------------------------------------------------------------------
# PUBLIC: API FUNCTIONS
# -----------------------------------------------------------------------------

def get_today() -> list[dict]:
    """Return today's dose schedule with taken status."""
    conn = get_db()
    today_str = str(date.today())
    rows = conn.execute('SELECT * FROM doses WHERE date = ? ORDER BY time ASC', (today_str,)).fetchall()
    conn.close()
    
    # Map row to dict
    return [dict(r) for r in rows]


def mark_taken(medicine_name: str, time: str) -> None:
    """Mark a dose as taken and announce via TTS."""
    conn = get_db()
    today_str = str(date.today())
    conn.execute('UPDATE doses SET taken = 1 WHERE date = ? AND medicine_name = ? AND time = ?', 
                 (today_str, medicine_name, time))
    conn.commit()
    conn.close()
    speak(f"{medicine_name} marked as taken.")


def get_followup() -> list[dict]:
    """Return days-remaining and end date for each active medicine."""
    conn = get_db()
    rows = conn.execute('SELECT * FROM medicines').fetchall()
    conn.close()
    
    result = []
    today = date.today()
    for row in rows:
        end_dt = datetime.strptime(row["end_date"], "%Y-%m-%d").date()
        remaining = max(0, (end_dt - today).days)
        result.append({
            "medicine_name": row["medicine_name"],
            "days_remaining": remaining,
            "end_date": row["end_date"],
        })
    return result


# -----------------------------------------------------------------------------
# INTERNAL: SCHEDULER
# -----------------------------------------------------------------------------

def _trigger(dose_name: str, dose_time: str) -> None:
    conn = get_db()
    today_str = str(date.today())
    row = conn.execute('SELECT taken FROM doses WHERE date=? AND medicine_name=? AND time=?', 
                       (today_str, dose_name, dose_time)).fetchone()
    conn.close()
    
    if row and not row['taken']:
        speak(f"Reminder: Time to take {dose_name}.")


def _check_missed() -> None:
    now = datetime.now().strftime("%H:%M")
    today_str = str(date.today())
    conn = get_db()
    rows = conn.execute('SELECT * FROM doses WHERE date = ? AND time < ? AND taken = 0', (today_str, now)).fetchall()
    
    for row in rows:
        msd = row['missed_count'] + 1
        conn.execute('UPDATE doses SET missed_count = ? WHERE id = ?', (msd, row['id']))
        if msd == 1:
            speak(f"You missed your dose of {row['medicine_name']}.")
        elif msd >= 3:
            print(f"ALERT: CAREGIVER ALERT: {row['medicine_name']} missed {msd} times.")
            speak(f"Alert: {row['medicine_name']} has been missed multiple times.")
            
    conn.commit()
    conn.close()


def _start_scheduler() -> None:
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED:
        return

    schedule.clear()
    conn = get_db()
    today_str = str(date.today())
    rows = conn.execute('SELECT DISTINCT time, medicine_name FROM doses WHERE date = ?', (today_str,)).fetchall()
    conn.close()
    
    for row in rows:
        schedule.every().day.at(row["time"]).do(_trigger, row["medicine_name"], row["time"])

    schedule.every(10).minutes.do(_check_missed)

    def _run():
        while True:
            schedule.run_pending()
            time.sleep(30)

    threading.Thread(target=_run, daemon=True, name="AarogyaScheduler").start()
    _SCHEDULER_STARTED = True
    print("OK Reminder scheduler started with SQLite backend.")
