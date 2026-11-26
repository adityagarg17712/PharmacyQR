"""
PharmacyQR – Flask backend (fixed)

Run:   pip install -r requirements.txt && python app.py
Env:   PORT (default 5001), SECRET_KEY, BASE_URL (public URL used inside QR codes),
       FLASK_DEBUG=1 (local debugging only), PHARMACIST_SIGNUP_CODE (allows pharmacist self-signup)
"""
import base64
import io
import os
import secrets
import socket
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps

import qrcode
from flask import (Flask, Response, jsonify, redirect, request, send_file,
                   send_from_directory, session)
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, 'static')   # ONLY this folder is public
DB_PATH = os.path.join(BASE_DIR, 'pharmacyqr.db')

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path='')


def _load_secret_key():
    """Env var wins; otherwise generate once and persist so sessions survive restarts."""
    key = os.environ.get('SECRET_KEY')
    if key:
        return key
    path = os.path.join(BASE_DIR, '.secret_key')
    if os.path.exists(path):
        return open(path).read().strip()
    key = secrets.token_hex(32)
    with open(path, 'w') as f:
        f.write(key)
    return key


app.secret_key = _load_secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax')

SLOT_ORDER = ('morning', 'afternoon', 'night')
SEED_NOTE = 'Morning vitals: Blood Pressure 124/82 mmHg, Pulse 74 bpm. Patient had oatmeal before medication.'
SEED_REFILL = '7 doses remaining in pillbox. Please prepare next 30-day refill.'


# ─── Network helpers ───────────────────────────────────────
def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('10.255.255.255', 1))
        return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return '127.0.0.1'
    finally:
        s.close()


def get_network_base_url():
    """Base URL embedded in QR codes (must be reachable from the patient's phone)."""
    env = os.environ.get('BASE_URL')
    if env:
        return env.rstrip('/') + '/'
    host = request.host
    if host.startswith('localhost') or host.startswith('127.'):
        port = host.split(':')[-1] if ':' in host else '80'
        return f'http://{get_local_ip()}:{port}/'
    return request.host_url


# ─── Database ──────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


SCHEMA = '''
CREATE TABLE IF NOT EXISTS patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT NOT NULL, age INTEGER,
    created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS prescriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rx_code TEXT UNIQUE NOT NULL, patient_id INTEGER NOT NULL,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (patient_id) REFERENCES patients(id));
CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT, prescription_id INTEGER NOT NULL, name TEXT NOT NULL,
    instruction TEXT DEFAULT 'Before food', frequency INTEGER DEFAULT 1,
    time_morning TEXT DEFAULT '08:00', time_afternoon TEXT DEFAULT '14:00', time_night TEXT DEFAULT '21:00',
    FOREIGN KEY (prescription_id) REFERENCES prescriptions(id));
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
    role TEXT NOT NULL, name TEXT NOT NULL, phone TEXT, email TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')));
CREATE TABLE IF NOT EXISTS caretaker_patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT, caretaker_id INTEGER NOT NULL, patient_id INTEGER NOT NULL,
    relationship TEXT DEFAULT 'Family', created_at TEXT DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (caretaker_id) REFERENCES users(id), FOREIGN KEY (patient_id) REFERENCES patients(id),
    UNIQUE(caretaker_id, patient_id));
CREATE TABLE IF NOT EXISTS dose_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, prescription_id INTEGER NOT NULL, medicine_name TEXT NOT NULL,
    dose_slot TEXT NOT NULL, log_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'taken',
    taken_at TEXT DEFAULT (datetime('now','localtime')), logged_by TEXT DEFAULT 'patient', notes TEXT,
    FOREIGN KEY (prescription_id) REFERENCES prescriptions(id),
    UNIQUE(prescription_id, medicine_name, dose_slot, log_date));
CREATE TABLE IF NOT EXISTS caretaker_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, caretaker_id INTEGER NOT NULL, patient_id INTEGER NOT NULL,
    note_text TEXT NOT NULL, category TEXT DEFAULT 'General',
    created_at TEXT DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (caretaker_id) REFERENCES users(id), FOREIGN KEY (patient_id) REFERENCES patients(id));
CREATE TABLE IF NOT EXISTS refill_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, prescription_id INTEGER NOT NULL, patient_id INTEGER NOT NULL,
    caretaker_id INTEGER, medicine_name TEXT, status TEXT DEFAULT 'pending', notes TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    FOREIGN KEY (prescription_id) REFERENCES prescriptions(id),
    FOREIGN KEY (patient_id) REFERENCES patients(id), FOREIGN KEY (caretaker_id) REFERENCES users(id));
'''


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    conn.commit()
    seed_demo_data(conn)
    cleanup_seed_duplicates(conn)
    conn.close()


def cleanup_seed_duplicates(conn):
    """Old versions re-inserted the demo note/refill on every restart; remove the copies."""
    conn.execute('DELETE FROM caretaker_notes WHERE note_text = ? AND id NOT IN '
                 '(SELECT MIN(id) FROM caretaker_notes WHERE note_text = ? GROUP BY caretaker_id, patient_id)',
                 (SEED_NOTE, SEED_NOTE))
    conn.execute('DELETE FROM refill_requests WHERE notes = ? AND id NOT IN '
                 '(SELECT MIN(id) FROM refill_requests WHERE notes = ? GROUP BY caretaker_id, patient_id)',
                 (SEED_REFILL, SEED_REFILL))
    conn.commit()


def seed_demo_data(conn):
    demo_users = [
        ('pharmacist', 'pharmacist123', 'pharmacist', 'Dr. Ramesh Gupta (Pharmacist)', '+91 98765 43210', 'dr.gupta@pharmacyqr.com'),
        ('caretaker', 'caretaker123', 'caretaker', 'Sunita Sharma (Caretaker)', '+91 98765 00001', 'sunita@careqr.com'),
        ('patient', 'patient123', 'patient', 'Piyush Tyagi (Patient)', '7581853400', 'piyush@example.com'),
    ]
    for username, pw, role, name, phone, email in demo_users:
        conn.execute('INSERT OR IGNORE INTO users (username, password, role, name, phone, email) VALUES (?,?,?,?,?,?)',
                     (username, generate_password_hash(pw), role, name, phone, email))
    conn.commit()

    # Fresh database -> create one demo patient so every portal has something to show
    if conn.execute('SELECT COUNT(*) FROM patients').fetchone()[0] == 0:
        cid = conn.execute("SELECT id FROM users WHERE username = 'caretaker'").fetchone()['id']
        pid = conn.execute('INSERT INTO patients (name, phone, age) VALUES (?,?,?)',
                           ('Piyush Tyagi', '7581853400', 68)).lastrowid
        rx = generate_rx_code()
        rxid = conn.execute('INSERT INTO prescriptions (rx_code, patient_id) VALUES (?,?)', (rx, pid)).lastrowid
        for name, instr, freq in (('Metformin 500mg', 'After food', 2), ('Amlodipine 5mg', 'Anytime', 1),
                                  ('Vitamin D3', 'With food', 3)):
            conn.execute('INSERT INTO medicines (prescription_id, name, instruction, frequency) VALUES (?,?,?,?)',
                         (rxid, name, instr, freq))
        conn.execute('INSERT INTO caretaker_patients (caretaker_id, patient_id, relationship) VALUES (?,?,?)',
                     (cid, pid, 'Daughter'))
        conn.execute('INSERT INTO caretaker_notes (caretaker_id, patient_id, note_text, category) VALUES (?,?,?,?)',
                     (cid, pid, SEED_NOTE, 'Vitals'))
        conn.execute('INSERT INTO refill_requests (prescription_id, patient_id, caretaker_id, medicine_name, status, notes) '
                     'VALUES (?,?,?,?,?,?)', (rxid, pid, cid, 'Metformin 500mg', 'pending', SEED_REFILL))
        conn.commit()


# ─── Helpers ───────────────────────────────────────────────
def generate_rx_code():
    return 'rx_' + secrets.token_urlsafe(8)


def slots_for(freq):
    """Single source of truth for which dose slots a frequency uses."""
    freq = max(1, min(int(freq or 1), 3))
    return {1: ['morning'], 2: ['morning', 'night'], 3: ['morning', 'afternoon', 'night']}[freq]


def slot_time(med, slot):
    return med['time_' + slot]


def norm_phone(raw):
    return ''.join(ch for ch in (raw or '') if ch.isdigit())[-10:]


def find_patient_by_phone(conn, raw, need_rx=False):
    """Match on the last 10 digits; newest prescription/patient first."""
    target = norm_phone(raw)
    if len(target) < 10:
        return None
    if need_rx:
        rows = conn.execute('''SELECT pt.id, pt.name, pt.phone, p.rx_code FROM prescriptions p
                               JOIN patients pt ON pt.id = p.patient_id ORDER BY p.id DESC''').fetchall()
    else:
        rows = conn.execute('SELECT id, name, phone, NULL AS rx_code FROM patients ORDER BY id DESC').fetchall()
    for r in rows:
        if norm_phone(r['phone']) == target:
            return r
    return None


def make_qr_png(data_str):
    qr = qrcode.QRCode(version=None, box_size=10, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data_str)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color='black', back_color='white').save(buf, format='PNG')
    return buf.getvalue()


def get_current_user():
    user_id, role = session.get('user_id'), session.get('role')
    if not user_id or not role:
        return None
    if role == 'patient' and not session.get('username'):
        return {'id': user_id, 'role': 'patient', 'name': session.get('name', 'Patient'),
                'phone': session.get('phone', ''), 'rx_code': session.get('rx_code', '')}
    conn = get_db()
    row = conn.execute('SELECT id, username, role, name, phone, email FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def api_role(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not session.get('user_id'):
                return jsonify(error='Please log in first.'), 401
            if session.get('role') not in roles:
                return jsonify(error='You do not have access to this action.'), 403
            return fn(*a, **kw)
        return wrapper
    return deco


def page_role(role):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if session.get('role') != role or not session.get('user_id'):
                return redirect(f'/login?role={role}')
            return fn(*a, **kw)
        return wrapper
    return deco


def caretaker_has_patient(conn, caretaker_id, patient_id):
    return conn.execute('SELECT 1 FROM caretaker_patients WHERE caretaker_id=? AND patient_id=?',
                        (caretaker_id, patient_id)).fetchone() is not None


# ─── Pages ─────────────────────────────────────────────────
@app.route('/')
def index():
    return send_from_directory(STATIC_DIR, 'index.html')


@app.route('/login')
def login_page():
    return send_from_directory(STATIC_DIR, 'login.html')


@app.route('/caretaker')
@page_role('caretaker')
def caretaker_page():
    return send_from_directory(STATIC_DIR, 'caretaker.html')


@app.route('/pharmacist')
@page_role('pharmacist')
def pharmacist_page():
    return send_from_directory(STATIC_DIR, 'pharmacist.html')


@app.route('/prescription')
@page_role('pharmacist')
def prescription_page():
    return send_from_directory(STATIC_DIR, 'prescription.html')


@app.route('/schedule/<rx_code>')          # public: opened by scanning the QR
def schedule_page(rx_code):
    return send_from_directory(STATIC_DIR, 'schedule.html')


# ─── Auth API ──────────────────────────────────────────────
@app.route('/api/auth/login', methods=['POST'])
def auth_login():
    data = request.get_json(silent=True) or {}
    role = (data.get('role') or '').strip().lower()
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    phone = (data.get('phone') or '').strip()
    rx_code = (data.get('rx_code') or '').strip()
    conn = get_db()
    try:
        if role == 'patient' and rx_code:
            row = conn.execute('''SELECT p.rx_code, pt.id AS patient_id, pt.name, pt.phone FROM prescriptions p
                                  JOIN patients pt ON pt.id = p.patient_id WHERE p.rx_code = ?''', (rx_code,)).fetchone()
            if not row:
                return jsonify(error='Prescription code not found. Please check your QR code or number.'), 404
            session.clear()
            session.update(user_id=row['patient_id'], role='patient', name=row['name'],
                           phone=row['phone'], rx_code=row['rx_code'])
            return jsonify(ok=True, redirect=f"/schedule/{row['rx_code']}",
                           user=dict(id=row['patient_id'], name=row['name'], phone=row['phone'],
                                     role='patient', rx_code=row['rx_code']))

        if role == 'patient' and phone:
            row = find_patient_by_phone(conn, phone, need_rx=True)
            if not row:
                return jsonify(error='No patient with a prescription found for this phone number (enter all 10 digits).'), 404
            session.clear()
            session.update(user_id=row['id'], role='patient', name=row['name'],
                           phone=row['phone'], rx_code=row['rx_code'])
            return jsonify(ok=True, redirect=f"/schedule/{row['rx_code']}",
                           user=dict(id=row['id'], name=row['name'], phone=row['phone'],
                                     role='patient', rx_code=row['rx_code']))

        if not username or not password:
            return jsonify(error='Username and password are required.'), 400
        u = conn.execute('SELECT * FROM users WHERE username = ? COLLATE NOCASE', (username,)).fetchone()
        if not u or not check_password_hash(u['password'], password):
            return jsonify(error='Invalid username or password.'), 401
    finally:
        conn.close()

    session.clear()
    session.update(user_id=u['id'], username=u['username'], role=u['role'], name=u['name'], phone=u['phone'] or '')
    dest = {'pharmacist': '/pharmacist', 'caretaker': '/caretaker'}.get(u['role'], '/')
    return jsonify(ok=True, redirect=dest,
                   user=dict(id=u['id'], username=u['username'], name=u['name'], role=u['role'], phone=u['phone'] or ''))


@app.route('/api/auth/register', methods=['POST'])
def auth_register():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    role = (data.get('role') or 'caretaker').strip().lower()
    name = (data.get('name') or '').strip()
    phone = (data.get('phone') or '').strip()
    email = (data.get('email') or '').strip()

    if not username or not password or not name:
        return jsonify(error='Username, password, and full name are required.'), 400
    if len(password) < 6:
        return jsonify(error='Password must be at least 6 characters.'), 400
    if role not in ('pharmacist', 'caretaker', 'patient'):
        return jsonify(error='Invalid role specified.'), 400
    if role == 'pharmacist':
        code = os.environ.get('PHARMACIST_SIGNUP_CODE')
        if not code or data.get('invite_code') != code:
            return jsonify(error='Pharmacist accounts cannot be self-registered.'), 403

    conn = get_db()
    try:
        if conn.execute('SELECT 1 FROM users WHERE username = ? COLLATE NOCASE', (username,)).fetchone():
            return jsonify(error='Username already taken. Please choose another.'), 409
        user_id = conn.execute('INSERT INTO users (username, password, role, name, phone, email) VALUES (?,?,?,?,?,?)',
                               (username, generate_password_hash(password), role, name, phone, email)).lastrowid
        conn.commit()
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 500
    finally:
        conn.close()

    session.clear()
    session.update(user_id=user_id, username=username, role=role, name=name, phone=phone)
    dest = {'pharmacist': '/pharmacist', 'caretaker': '/caretaker'}.get(role, '/')
    return jsonify(ok=True, redirect=dest, user=dict(id=user_id, username=username, name=name, role=role, phone=phone)), 201


@app.route('/api/auth/me')
def auth_me():
    u = get_current_user()
    return jsonify(authenticated=bool(u), user=u)


@app.route('/api/auth/logout', methods=['POST', 'GET'])
def auth_logout():
    session.clear()
    return jsonify(ok=True, message='Logged out successfully.')


# ─── Prescriptions ─────────────────────────────────────────
@app.route('/api/prescription', methods=['POST'])
@api_role('pharmacist')
def create_prescription():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    phone = (data.get('phone') or '').strip()
    meds = data.get('medicines') or []
    try:
        age = int(data['age']) if str(data.get('age') or '').strip() else None
    except ValueError:
        return jsonify(error='Age must be a number.'), 400

    if not name or not phone:
        return jsonify(error='Patient name and phone are required.'), 400
    if len(norm_phone(phone)) < 10:
        return jsonify(error='Please enter a valid 10-digit phone number.'), 400
    if not meds:
        return jsonify(error='At least one medicine is required.'), 400

    rx_code = generate_rx_code()
    conn = get_db()
    try:
        # Reuse the patient if same name + phone (so caretaker links & history stay intact)
        pid = None
        for r in conn.execute('SELECT id, name, phone FROM patients ORDER BY id DESC'):
            if r['name'].strip().lower() == name.lower() and norm_phone(r['phone']) == norm_phone(phone):
                pid = r['id']
                if age is not None:
                    conn.execute('UPDATE patients SET age = ? WHERE id = ?', (age, pid))
                break
        if pid is None:
            pid = conn.execute('INSERT INTO patients (name, phone, age) VALUES (?,?,?)', (name, phone, age)).lastrowid
        rx_id = conn.execute('INSERT INTO prescriptions (rx_code, patient_id) VALUES (?,?)', (rx_code, pid)).lastrowid
        for m in meds:
            mname = (m.get('name') or '').strip()
            if not mname:
                continue
            conn.execute('''INSERT INTO medicines (prescription_id, name, instruction, frequency,
                            time_morning, time_afternoon, time_night) VALUES (?,?,?,?,?,?,?)''',
                         (rx_id, mname, m.get('instruction') or 'Before food',
                          max(1, min(int(m.get('frequency') or 1), 3)),
                          m.get('timeMorning') or '08:00', m.get('timeAfternoon') or '14:00',
                          m.get('timeNight') or '21:00'))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return jsonify(error=f'Database error: {e}'), 500
    finally:
        conn.close()

    url = f'{get_network_base_url()}schedule/{rx_code}'
    return jsonify(rx_code=rx_code, schedule_url=url,
                   qr_png_base64=base64.b64encode(make_qr_png(url)).decode(),
                   patient_name=name, patient_phone=phone,
                   created_at=datetime.now().strftime('%d %b %Y, %I:%M %p')), 201


@app.route('/api/prescription/<rx_code>')
def get_prescription(rx_code):
    conn = get_db()
    row = conn.execute('''SELECT p.id AS prescription_id, p.rx_code, p.created_at,
                                 pt.id AS patient_id, pt.name, pt.phone, pt.age
                          FROM prescriptions p JOIN patients pt ON pt.id = p.patient_id
                          WHERE p.rx_code = ?''', (rx_code,)).fetchone()
    if not row:
        conn.close()
        return jsonify(error='Prescription not found.'), 404
    meds = conn.execute('SELECT * FROM medicines WHERE prescription_id = ? ORDER BY id', (row['prescription_id'],)).fetchall()
    care = conn.execute('''SELECT u.name, u.phone, cp.relationship FROM caretaker_patients cp
                           JOIN users u ON u.id = cp.caretaker_id WHERE cp.patient_id = ? LIMIT 1''',
                        (row['patient_id'],)).fetchone()
    conn.close()

    med_list = []
    for m in meds:
        d = {k: m[k] for k in ('id', 'name', 'instruction', 'frequency', 'time_morning', 'time_afternoon', 'time_night')}
        d['slots'] = [{'slot': s, 'time': slot_time(m, s)} for s in slots_for(m['frequency'])]
        med_list.append(d)
    return jsonify(prescription_id=row['prescription_id'], rx_code=row['rx_code'], created_at=row['created_at'],
                   patient=dict(id=row['patient_id'], name=row['name'], phone=row['phone'], age=row['age']),
                   medicines=med_list, caretaker=dict(care) if care else None)


@app.route('/api/prescriptions')
@api_role('pharmacist')
def list_prescriptions():
    conn = get_db()
    rows = conn.execute('''SELECT p.id, p.rx_code, p.created_at, pt.name, pt.phone, pt.age,
                           (SELECT COUNT(*) FROM medicines m WHERE m.prescription_id = p.id) AS medicine_count
                           FROM prescriptions p JOIN patients pt ON pt.id = p.patient_id
                           ORDER BY p.id DESC''').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ─── Dose logging ──────────────────────────────────────────
@app.route('/api/dose-log', methods=['POST'])
def log_dose():
    """Patients use this from the QR schedule page (no login); caretakers when logged in."""
    data = request.get_json(silent=True) or {}
    rx_code = (data.get('rx_code') or '').strip()
    med = (data.get('medicine_name') or '').strip()
    slot = (data.get('dose_slot') or '').strip().lower()
    log_date = data.get('log_date') or date.today().isoformat()
    status = (data.get('status') or 'taken').strip().lower()
    notes = data.get('notes', '')
    logged_by = 'caretaker' if session.get('role') == 'caretaker' else 'patient'

    if not rx_code or not med or slot not in SLOT_ORDER:
        return jsonify(error='Prescription code, medicine name and a valid slot are required.'), 400
    if status not in ('taken', 'missed', 'pending'):
        return jsonify(error='Invalid status.'), 400

    conn = get_db()
    try:
        rx = conn.execute('SELECT id, patient_id FROM prescriptions WHERE rx_code = ?', (rx_code,)).fetchone()
        if not rx:
            return jsonify(error='Prescription not found.'), 404
        if logged_by == 'caretaker' and not caretaker_has_patient(conn, session['user_id'], rx['patient_id']):
            return jsonify(error='This patient is not linked to your account.'), 403
        if status == 'pending':
            conn.execute('DELETE FROM dose_logs WHERE prescription_id=? AND medicine_name=? AND dose_slot=? AND log_date=?',
                         (rx['id'], med, slot, log_date))
        else:
            conn.execute('''INSERT INTO dose_logs (prescription_id, medicine_name, dose_slot, log_date, status, taken_at, logged_by, notes)
                            VALUES (?,?,?,?,?, datetime('now','localtime'), ?, ?)
                            ON CONFLICT(prescription_id, medicine_name, dose_slot, log_date)
                            DO UPDATE SET status = excluded.status, taken_at = datetime('now','localtime'),
                                          logged_by = excluded.logged_by, notes = excluded.notes''',
                         (rx['id'], med, slot, log_date, status, logged_by, notes))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 500
    finally:
        conn.close()
    return jsonify(ok=True, status=status, logged_by=logged_by, taken_at=datetime.now().strftime('%I:%M %p'))


@app.route('/api/dose-logs/<rx_code>')
def get_dose_logs(rx_code):
    log_date = request.args.get('date', date.today().isoformat())
    conn = get_db()
    rx = conn.execute('SELECT id FROM prescriptions WHERE rx_code = ?', (rx_code,)).fetchone()
    if not rx:
        conn.close()
        return jsonify(error='Prescription not found.'), 404
    logs = conn.execute('''SELECT medicine_name, dose_slot, status, taken_at, logged_by, notes FROM dose_logs
                           WHERE prescription_id = ? AND log_date = ?''', (rx['id'], log_date)).fetchall()
    conn.close()
    return jsonify(rx_code=rx_code, date=log_date, logs=[dict(l) for l in logs])


# ─── Caretaker API ─────────────────────────────────────────
@app.route('/api/caretaker/patients')
@api_role('caretaker')
def get_caretaker_patients():
    conn = get_db()
    cid = session['user_id']
    c_user = conn.execute('SELECT id, name, phone, email FROM users WHERE id = ?', (cid,)).fetchone()
    linked = conn.execute('''SELECT cp.relationship, cp.created_at AS linked_since,
                                    pt.id AS patient_id, pt.name AS patient_name, pt.phone AS patient_phone, pt.age AS patient_age
                             FROM caretaker_patients cp JOIN patients pt ON pt.id = cp.patient_id
                             WHERE cp.caretaker_id = ? ORDER BY pt.name''', (cid,)).fetchall()
    today = date.today().isoformat()
    out = []
    for lr in linked:
        pid = lr['patient_id']
        rx = conn.execute('SELECT id, rx_code, created_at FROM prescriptions WHERE patient_id = ? ORDER BY id DESC LIMIT 1',
                          (pid,)).fetchone()
        meds_list, scheduled, taken = [], 0, 0
        if rx:
            meds = conn.execute('SELECT * FROM medicines WHERE prescription_id = ? ORDER BY id', (rx['id'],)).fetchall()
            logs = {(l['medicine_name'], l['dose_slot']): l for l in conn.execute(
                'SELECT * FROM dose_logs WHERE prescription_id = ? AND log_date = ?', (rx['id'], today))}
            for m in meds:
                d = {k: m[k] for k in ('id', 'name', 'instruction', 'frequency', 'time_morning', 'time_afternoon', 'time_night')}
                d['slots'] = []
                for s in slots_for(m['frequency']):
                    scheduled += 1
                    lg = logs.get((m['name'], s))
                    status = lg['status'] if lg else 'pending'
                    taken += status == 'taken'
                    d['slots'].append({'slot': s, 'time': slot_time(m, s), 'status': status,
                                       'taken_at': lg['taken_at'] if lg else None,
                                       'logged_by': lg['logged_by'] if lg else None,
                                       'notes': lg['notes'] if lg else None})
                meds_list.append(d)
        notes = conn.execute('SELECT id, note_text, category, created_at FROM caretaker_notes WHERE patient_id = ? '
                             'ORDER BY id DESC LIMIT 5', (pid,)).fetchall()
        refills = conn.execute('SELECT id, medicine_name, status, notes, created_at FROM refill_requests '
                               'WHERE patient_id = ? ORDER BY id DESC LIMIT 3', (pid,)).fetchall()
        out.append({'patient_id': pid, 'name': lr['patient_name'], 'phone': lr['patient_phone'],
                    'age': lr['patient_age'], 'relationship': lr['relationship'], 'linked_since': lr['linked_since'],
                    'prescription': dict(rx) if rx else None, 'medicines': meds_list,
                    'adherence_today': {'scheduled': scheduled, 'taken': taken, 'pending': scheduled - taken,
                                        'percentage': int(taken / scheduled * 100) if scheduled else 100},
                    'recent_notes': [dict(n) for n in notes], 'refill_requests': [dict(r) for r in refills]})
    conn.close()
    return jsonify(caretaker=dict(c_user) if c_user else None, today=today, patients=out)


@app.route('/api/caretaker/link-patient', methods=['POST'])
@api_role('caretaker')
def caretaker_link_patient():
    data = request.get_json(silent=True) or {}
    query = (data.get('query') or '').strip()
    relationship = (data.get('relationship') or 'Family').strip()
    if not query:
        return jsonify(error='Please enter an Rx Code or patient phone number.'), 400

    conn = get_db()
    try:
        pid = None
        if query.startswith('rx_'):
            r = conn.execute('SELECT patient_id FROM prescriptions WHERE rx_code = ?', (query,)).fetchone()
            pid = r['patient_id'] if r else None
        else:
            r = find_patient_by_phone(conn, query, need_rx=True)
            pid = r['id'] if r else None
        if not pid:
            return jsonify(error='No patient found matching that Rx Code or phone number (enter all 10 digits).'), 404
        conn.execute('''INSERT INTO caretaker_patients (caretaker_id, patient_id, relationship) VALUES (?,?,?)
                        ON CONFLICT(caretaker_id, patient_id) DO UPDATE SET relationship = excluded.relationship''',
                     (session['user_id'], pid, relationship))
        conn.commit()
        pt = conn.execute('SELECT name FROM patients WHERE id = ?', (pid,)).fetchone()
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 500
    finally:
        conn.close()
    return jsonify(ok=True, message=f"Successfully linked {pt['name']} as your {relationship}!", patient_name=pt['name'])


@app.route('/api/caretaker/notes/<int:patient_id>')
@api_role('caretaker')
def get_caretaker_notes(patient_id):
    conn = get_db()
    if not caretaker_has_patient(conn, session['user_id'], patient_id):
        conn.close()
        return jsonify(error='This patient is not linked to your account.'), 403
    rows = conn.execute('''SELECT cn.id, cn.note_text, cn.category, cn.created_at, u.name AS caretaker_name
                           FROM caretaker_notes cn JOIN users u ON u.id = cn.caretaker_id
                           WHERE cn.patient_id = ? ORDER BY cn.id DESC''', (patient_id,)).fetchall()
    conn.close()
    return jsonify(notes=[dict(r) for r in rows])


@app.route('/api/caretaker/notes', methods=['POST'])
@api_role('caretaker')
def add_caretaker_note():
    data = request.get_json(silent=True) or {}
    pid = data.get('patient_id')
    text = (data.get('note_text') or '').strip()
    category = (data.get('category') or 'General').strip()
    if not pid or not text:
        return jsonify(error='Patient ID and note text are required.'), 400
    conn = get_db()
    try:
        if not caretaker_has_patient(conn, session['user_id'], pid):
            return jsonify(error='This patient is not linked to your account.'), 403
        nid = conn.execute('INSERT INTO caretaker_notes (caretaker_id, patient_id, note_text, category) VALUES (?,?,?,?)',
                           (session['user_id'], pid, text, category)).lastrowid
        conn.commit()
        row = conn.execute('SELECT id, note_text, category, created_at FROM caretaker_notes WHERE id = ?', (nid,)).fetchone()
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 500
    finally:
        conn.close()
    return jsonify(ok=True, note=dict(row)), 201


@app.route('/api/caretaker/refill', methods=['POST'])
@api_role('caretaker')
def request_refill():
    data = request.get_json(silent=True) or {}
    pid = data.get('patient_id')
    medicine = (data.get('medicine_name') or 'Prescription Refill').strip()
    notes = (data.get('notes') or '').strip()
    if not pid:
        return jsonify(error='Patient ID is required.'), 400
    conn = get_db()
    try:
        if not caretaker_has_patient(conn, session['user_id'], pid):
            return jsonify(error='This patient is not linked to your account.'), 403
        rx = conn.execute('SELECT id FROM prescriptions WHERE patient_id = ? ORDER BY id DESC LIMIT 1', (pid,)).fetchone()
        if not rx:
            return jsonify(error='No prescription found for this patient.'), 404
        conn.execute('''INSERT INTO refill_requests (prescription_id, patient_id, caretaker_id, medicine_name, status, notes)
                        VALUES (?,?,?,?, 'pending', ?)''', (rx['id'], pid, session['user_id'], medicine, notes))
        conn.commit()
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 500
    finally:
        conn.close()
    return jsonify(ok=True, message='Refill request submitted to the pharmacy!')


# ─── Pharmacist API ────────────────────────────────────────
@app.route('/api/pharmacist/overview')
@api_role('pharmacist')
def pharmacist_overview():
    conn = get_db()
    total_rx = conn.execute('SELECT COUNT(*) FROM prescriptions').fetchone()[0]
    total_pt = conn.execute('SELECT COUNT(DISTINCT id) FROM patients').fetchone()[0]
    refills = conn.execute('''SELECT r.id, r.medicine_name, r.status, r.notes, r.created_at,
                                     pt.name AS patient_name, pt.phone AS patient_phone,
                                     u.name AS caretaker_name, u.phone AS caretaker_phone, p.rx_code
                              FROM refill_requests r JOIN patients pt ON pt.id = r.patient_id
                              LEFT JOIN users u ON u.id = r.caretaker_id
                              JOIN prescriptions p ON p.id = r.prescription_id
                              ORDER BY r.id DESC LIMIT 20''').fetchall()
    rxs = conn.execute('''SELECT p.id, p.rx_code, p.created_at, pt.id AS patient_id, pt.name AS patient_name,
                                 pt.phone AS patient_phone, pt.age AS patient_age,
                                 (SELECT COUNT(*) FROM medicines m WHERE m.prescription_id = p.id) AS med_count
                          FROM prescriptions p JOIN patients pt ON pt.id = p.patient_id
                          ORDER BY p.id DESC LIMIT 50''').fetchall()
    conn.close()
    return jsonify(total_prescriptions=total_rx, total_patients=total_pt,
                   refill_requests=[dict(r) for r in refills], prescriptions=[dict(r) for r in rxs])


@app.route('/api/pharmacist/refill/<int:refill_id>/status', methods=['POST'])
@api_role('pharmacist')
def update_refill_status(refill_id):
    status = ((request.get_json(silent=True) or {}).get('status') or 'ready').strip()
    if status not in ('pending', 'preparing', 'ready', 'completed'):
        return jsonify(error='Invalid status.'), 400
    conn = get_db()
    conn.execute('UPDATE refill_requests SET status = ? WHERE id = ?', (status, refill_id))
    conn.commit()
    conn.close()
    return jsonify(ok=True, status=status)


# ─── QR image & calendar alarm ─────────────────────────────
@app.route('/api/qr-image/<rx_code>')
def qr_image(rx_code):
    conn = get_db()
    ok = conn.execute('SELECT 1 FROM prescriptions WHERE rx_code = ?', (rx_code,)).fetchone()
    conn.close()
    if not ok:
        return jsonify(error='Prescription not found.'), 404
    png = make_qr_png(f'{get_network_base_url()}schedule/{rx_code}')
    return send_file(io.BytesIO(png), mimetype='image/png', download_name=f'PharmacyQR_{rx_code}.png')


@app.route('/api/alarm.ics')
def alarm_ics():
    med = ''.join(c for c in request.args.get('med', 'Medicine') if c.isalnum() or c in ' .-_()')[:60] or 'Medicine'
    try:
        hour, minute = map(int, request.args.get('time', '08:00').split(':'))
        start = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return jsonify(error='Invalid time. Use HH:MM.'), 400
    if start < datetime.now():
        start += timedelta(days=1)
    end = start + timedelta(minutes=5)
    fmt = '%Y%m%dT%H%M%S'
    ics = ('BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//PharmacyQR//Medicine Reminder//EN\r\nCALSCALE:GREGORIAN\r\n'
           'METHOD:PUBLISH\r\nBEGIN:VEVENT\r\n'
           f'UID:{secrets.token_hex(6)}@pharmacyqr\r\nDTSTAMP:{datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")}\r\n'
           f'DTSTART:{start.strftime(fmt)}\r\nDTEND:{end.strftime(fmt)}\r\nRRULE:FREQ=DAILY\r\n'
           f'SUMMARY:Take {med}\r\nDESCRIPTION:Medicine reminder from PharmacyQR\r\nSTATUS:CONFIRMED\r\n'
           f'BEGIN:VALARM\r\nTRIGGER:PT0M\r\nACTION:DISPLAY\r\nDESCRIPTION:Time to take {med}!\r\nEND:VALARM\r\n'
           'END:VEVENT\r\nEND:VCALENDAR\r\n')
    return Response(ics, mimetype='text/calendar',
                    headers={'Content-Disposition': f'inline; filename="Reminder_{med}.ics"'})


init_db()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    print('\n  PharmacyQR running')
    print(f'  -> Local:   http://localhost:{port}')
    print(f'  -> Network: http://{get_local_ip()}:{port}  (use this on your phone, same Wi-Fi)\n')
    # debug=True on 0.0.0.0 exposes the Werkzeug console to your whole network -> opt-in only
    app.run(debug=os.environ.get('FLASK_DEBUG') == '1', host='0.0.0.0', port=port)
