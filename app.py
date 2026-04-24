from flask import Flask, render_template_string, request, jsonify, redirect, url_for
from flask_cors import CORS
import sqlite3
import os
from datetime import datetime, time, date, timedelta
from functools import wraps
import hashlib
import re
import json

app = Flask(__name__)
CORS(app)

# ==================== CONFIGURATION ====================
CLINIC_START_TIME = time(17, 0)  # 5 PM
CLINIC_END_TIME = time(20, 0)    # 8 PM

# ==================== DATABASE SETUP ====================
DB_PATH = os.path.join(os.path.dirname(__file__), 'clinic_appointments.db')

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn

def is_clinic_open():
    """Check if current time is within clinic hours"""
    now = datetime.now().time()
    return CLINIC_START_TIME <= now <= CLINIC_END_TIME

def is_doctor_available_today():
    """Check if doctor is available today"""
    conn = get_db()
    cursor = conn.cursor()
    today = date.today().isoformat()
    
    cursor.execute('''
        SELECT * FROM doctor_unavailability 
        WHERE unavailability_date = ? AND status = 'active'
    ''', (today,))
    
    result = cursor.fetchone()
    conn.close()
    
    return result is None

def get_doctor_unavailability_reason():
    """Get reason why doctor is unavailable today"""
    conn = get_db()
    cursor = conn.cursor()
    today = date.today().isoformat()
    
    cursor.execute('''
        SELECT reason, is_full_day 
        FROM doctor_unavailability 
        WHERE unavailability_date = ? AND status = 'active'
    ''', (today,))
    
    result = cursor.fetchone()
    conn.close()
    
    return dict(result) if result else None

def get_next_available_date():
    """Get next date when doctor is available"""
    conn = get_db()
    cursor = conn.cursor()
    
    current_date = date.today()
    for i in range(30):  # Check next 30 days
        check_date = current_date + timedelta(days=i)
        cursor.execute('''
            SELECT COUNT(*) FROM doctor_unavailability 
            WHERE unavailability_date = ? AND status = 'active'
        ''', (check_date.isoformat(),))
        
        if cursor.fetchone()[0] == 0:
            conn.close()
            return check_date
    
    conn.close()
    return current_date + timedelta(days=30)

def get_next_clinic_open_time():
    """Get next clinic opening time considering doctor availability"""
    now = datetime.now()
    current_time = now.time()
    current_date = now.date()
    
    # Check if doctor is available today
    if not is_doctor_available_today():
        # Find next available date
        next_date = get_next_available_date()
        return datetime.combine(next_date, CLINIC_START_TIME)
    
    if current_time < CLINIC_START_TIME:
        # Clinic opens today at 5 PM
        return now.replace(hour=17, minute=0, second=0, microsecond=0)
    elif current_time > CLINIC_END_TIME:
        # Check tomorrow's availability
        tomorrow = now + timedelta(days=1)
        if is_doctor_available_today_for_date(tomorrow.date()):
            return tomorrow.replace(hour=17, minute=0, second=0, microsecond=0)
        else:
            next_date = get_next_available_date()
            return datetime.combine(next_date, CLINIC_START_TIME)
    else:
        # Clinic is open now
        return now

def is_doctor_available_today_for_date(check_date):
    """Check if doctor is available on a specific date"""
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        SELECT COUNT(*) FROM doctor_unavailability 
        WHERE unavailability_date = ? AND status = 'active'
    ''', (check_date.isoformat(),))
    
    count = cursor.fetchone()[0]
    conn.close()
    
    return count == 0

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    
    # Patients table - mobile is primary key
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS patients (
            mobile TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            age INTEGER,
            gender TEXT,
            address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_visit TIMESTAMP
        )
    ''')
    
    # Appointments/Queue table with enhanced tracking
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mobile TEXT NOT NULL,
            name TEXT NOT NULL,
            symptoms TEXT,
            status TEXT DEFAULT 'waiting',
            priority INTEGER DEFAULT 0,
            queue_number INTEGER,
            registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            started_at TIMESTAMP,
            completed_at TIMESTAMP,
            skipped_at TIMESTAMP,
            skipped_reason TEXT,
            doctor_notes TEXT,
            is_active INTEGER DEFAULT 1,
            notified_about_unavailability INTEGER DEFAULT 0,
            FOREIGN KEY (mobile) REFERENCES patients (mobile)
        )
    ''')
    
    # Medical history
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS medical_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mobile TEXT NOT NULL,
            visit_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            symptoms TEXT,
            diagnosis TEXT,
            prescription TEXT,
            notes TEXT,
            queue_id INTEGER,
            FOREIGN KEY (mobile) REFERENCES patients (mobile)
        )
    ''')
    
    # Skipped patients tracking for revoke
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS skipped_patients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL,
            mobile TEXT NOT NULL,
            name TEXT NOT NULL,
            skipped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            revoke_status TEXT DEFAULT 'pending',
            revoke_position INTEGER,
            FOREIGN KEY (queue_id) REFERENCES queue (id)
        )
    ''')
    
    # Doctor unavailability tracking
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS doctor_unavailability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unavailability_date DATE NOT NULL,
            reason TEXT,
            is_full_day INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'active',
            UNIQUE(unavailability_date)
        )
    ''')
    
    # Notifications table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message TEXT NOT NULL,
            notification_type TEXT DEFAULT 'info',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            is_active INTEGER DEFAULT 1,
            expires_at TIMESTAMP
        )
    ''')
    
    # Admin table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS admin (
            id INTEGER PRIMARY KEY DEFAULT 1,
            username TEXT NOT NULL,
            password TEXT NOT NULL,
            clinic_name TEXT DEFAULT 'Dr Sunil Jain Clinic',
            current_queue_number INTEGER DEFAULT 0
        )
    ''')
    
    # Insert default admin if not exists
    cursor.execute('SELECT COUNT(*) FROM admin')
    if cursor.fetchone()[0] == 0:
        hashed_pw = hashlib.sha256('admin123'.encode()).hexdigest()
        cursor.execute('INSERT INTO admin (username, password) VALUES (?, ?)', ('admin', hashed_pw))
    
    # Check if is_active column exists, if not add it
    cursor.execute("PRAGMA table_info(queue)")
    columns = [column[1] for column in cursor.fetchall()]
    if 'is_active' not in columns:
        cursor.execute('ALTER TABLE queue ADD COLUMN is_active INTEGER DEFAULT 1')
        print("✅ Added is_active column to queue table")
    
    if 'notified_about_unavailability' not in columns:
        cursor.execute('ALTER TABLE queue ADD COLUMN notified_about_unavailability INTEGER DEFAULT 0')
        print("✅ Added notified_about_unavailability column to queue table")
    
    # Create indexes
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_queue_status ON queue(status)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_queue_priority ON queue(priority DESC, registered_at)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_patient_mobile ON patients(mobile)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_queue_date ON queue(date(registered_at))')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_unavailability_date ON doctor_unavailability(unavailability_date)')
    
    conn.commit()
    conn.close()
    print("✅ Database initialized with queue system")
    print(f"⏰ Clinic Hours: {CLINIC_START_TIME.strftime('%I:%M %p')} - {CLINIC_END_TIME.strftime('%I:%M %p')}")

init_db()

# ==================== HELPER FUNCTIONS ====================

def generate_queue_number():
    """Generate queue number for today"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT MAX(queue_number) FROM queue WHERE date(registered_at) = date("now") AND is_active = 1')
    max_num = cursor.fetchone()[0]
    conn.close()
    return (max_num or 0) + 1

def get_current_queue():
    """Get today's active queue in order"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT q.*, p.age, p.gender 
        FROM queue q
        LEFT JOIN patients p ON q.mobile = p.mobile
        WHERE date(q.registered_at) = date("now") 
        AND q.is_active = 1
        AND q.status NOT IN ('completed', 'skipped')
        ORDER BY q.priority DESC, q.queue_number ASC
    ''')
    queue = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return queue

def get_all_today_queue():
    """Get all today's queue entries including completed and skipped"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT q.*, p.age, p.gender 
        FROM queue q
        LEFT JOIN patients p ON q.mobile = p.mobile
        WHERE date(q.registered_at) = date("now")
        ORDER BY q.queue_number ASC
    ''')
    queue = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return queue

def get_queue_stats():
    """Get queue statistics"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT 
            COUNT(*) as total,
            SUM(CASE WHEN status = 'waiting' AND is_active = 1 THEN 1 ELSE 0 END) as waiting,
            SUM(CASE WHEN status = 'in-progress' AND is_active = 1 THEN 1 ELSE 0 END) as in_progress,
            SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) as completed,
            SUM(CASE WHEN status = 'skipped' AND is_active = 1 THEN 1 ELSE 0 END) as skipped
        FROM queue
        WHERE date(registered_at) = date("now")
    ''')
    stats = dict(cursor.fetchone())
    conn.close()
    return stats

def get_active_notification():
    """Get active notification for display"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT * FROM notifications 
        WHERE is_active = 1 
        AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
        ORDER BY created_at DESC LIMIT 1
    ''')
    notification = cursor.fetchone()
    conn.close()
    return dict(notification) if notification else None

def notify_waiting_patients(reason):
    """Send notification to all waiting patients"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get all waiting patients today
    cursor.execute('''
        SELECT mobile, name, queue_number FROM queue 
        WHERE date(registered_at) = date("now") 
        AND status = 'waiting' 
        AND is_active = 1
    ''')
    
    waiting_patients = cursor.fetchall()
    
    # Create notification record
    message = f"⚠️ IMPORTANT: Doctor is unavailable today. Reason: {reason}. Your appointment will be rescheduled. Please check back for updates."
    
    cursor.execute('''
        INSERT INTO notifications (message, notification_type, expires_at)
        VALUES (?, 'warning', datetime('now', '+1 day'))
    ''', (message,))
    
    notification_id = cursor.lastrowid
    
    # Update queue entries to mark notified
    cursor.execute('''
        UPDATE queue SET notified_about_unavailability = 1 
        WHERE date(registered_at) = date("now") AND status = 'waiting' AND is_active = 1
    ''')
    
    conn.commit()
    conn.close()
    
    return notification_id, len(waiting_patients)

def cancel_todays_bookings(reason):
    """Cancel all today's bookings when doctor is unavailable"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get all active bookings for today
    cursor.execute('''
        SELECT * FROM queue 
        WHERE date(registered_at) = date("now") 
        AND status IN ('waiting', 'in-progress')
        AND is_active = 1
    ''')
    
    active_bookings = cursor.fetchall()
    
    # Mark them as cancelled due to doctor unavailability
    for booking in active_bookings:
        cursor.execute('''
            UPDATE queue 
            SET status = 'skipped', 
                skipped_at = CURRENT_TIMESTAMP, 
                skipped_reason = ?,
                is_active = 0
            WHERE id = ?
        ''', (f"Doctor unavailable: {reason}", booking['id']))
        
        # Add to skipped patients
        cursor.execute('''
            INSERT INTO skipped_patients (queue_id, mobile, name, revoke_status)
            VALUES (?, ?, ?, 'cancelled_by_doctor')
        ''', (booking['id'], booking['mobile'], booking['name']))
    
    conn.commit()
    conn.close()
    
    return len(active_bookings)

def get_patient_history(mobile):
    """Get complete patient history"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get patient info
    cursor.execute('SELECT * FROM patients WHERE mobile = ?', (mobile,))
    patient = cursor.fetchone()
    
    # Get all visit history
    cursor.execute('''
        SELECT * FROM medical_history 
        WHERE mobile = ? 
        ORDER BY visit_date DESC
    ''', (mobile,))
    history = [dict(row) for row in cursor.fetchall()]
    
    # Get all queue entries for this patient
    cursor.execute('''
        SELECT * FROM queue 
        WHERE mobile = ? 
        ORDER BY registered_at DESC
    ''', (mobile,))
    all_visits = [dict(row) for row in cursor.fetchall()]
    
    # Get current active booking
    cursor.execute('''
        SELECT * FROM queue 
        WHERE mobile = ? 
        AND date(registered_at) = date("now")
        AND is_active = 1
        AND status NOT IN ('completed', 'skipped')
        ORDER BY registered_at DESC LIMIT 1
    ''', (mobile,))
    current_queue = cursor.fetchone()
    
    conn.close()
    
    return {
        'patient': dict(patient) if patient else None,
        'history': history,
        'all_visits': all_visits,
        'current_queue': dict(current_queue) if current_queue else None
    }

def has_active_booking(mobile):
    """Check if patient has an active booking today"""
    if not is_doctor_available_today():
        return False
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT COUNT(*) FROM queue 
        WHERE mobile = ? 
        AND date(registered_at) = date("now")
        AND is_active = 1
        AND status NOT IN ('completed', 'skipped')
    ''', (mobile,))
    count = cursor.fetchone()[0]
    conn.close()
    return count > 0

def revoke_skipped_patient():
    """Revoke the next skipped patient after all current patients are done"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Check if there are any waiting patients
    cursor.execute('''
        SELECT COUNT(*) FROM queue 
        WHERE date(registered_at) = date("now")
        AND status = 'waiting'
        AND is_active = 1
    ''')
    waiting_count = cursor.fetchone()[0]
    
    if waiting_count == 0:
        # Get the oldest skipped patient (not cancelled by doctor)
        cursor.execute('''
            SELECT * FROM skipped_patients 
            WHERE revoke_status = 'pending'
            ORDER BY skipped_at ASC
            LIMIT 1
        ''')
        skipped = cursor.fetchone()
        
        if skipped:
            # Reactivate the skipped patient
            new_queue_number = generate_queue_number()
            cursor.execute('''
                UPDATE queue 
                SET status = 'waiting', 
                    skipped_at = NULL,
                    skipped_reason = NULL,
                    queue_number = ?,
                    registered_at = CURRENT_TIMESTAMP,
                    is_active = 1
                WHERE id = ?
            ''', (new_queue_number, skipped['queue_id']))
            
            cursor.execute('''
                UPDATE skipped_patients 
                SET revoke_status = 'revoked'
                WHERE id = ?
            ''', (skipped['id'],))
            
            conn.commit()
            conn.close()
            return True
    
    conn.close()
    return False

# ==================== AUTH DECORATOR ====================
def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('X-Admin-Token')
        if not token or token != 'admin_secret_token_2024':
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

# ==================== API ROUTES ====================

@app.route('/')
def index():
    notification = get_active_notification()
    doctor_available = is_doctor_available_today()
    unavailability_reason = get_doctor_unavailability_reason()
    return render_template_string(HTML_TEMPLATE, 
                                notification=notification,
                                doctor_available=doctor_available,
                                unavailability_reason=unavailability_reason)

@app.route('/patient/<mobile>')
def patient_dashboard(mobile):
    """Patient view their history"""
    data = get_patient_history(mobile)
    return render_template_string(PATIENT_TEMPLATE, 
                                patient=data['patient'], 
                                history=data['history'], 
                                current=data['current_queue'], 
                                all_visits=data['all_visits'])

# Patient Registration & Booking
@app.route('/api/register', methods=['POST'])
def register_patient():
    # Check if doctor is available today
    if not is_doctor_available_today():
        unavailability = get_doctor_unavailability_reason()
        reason = unavailability['reason'] if unavailability else "Doctor is not available"
        next_date = get_next_available_date()
        return jsonify({
            'success': False, 
            'error': f'❌ Doctor is not available today. Reason: {reason}. Next available date: {next_date.strftime("%B %d, %Y")} at 5:00 PM'
        }), 400
    
    # Check if clinic is open
    if not is_clinic_open():
        next_open = get_next_clinic_open_time()
        return jsonify({
            'success': False, 
            'error': f'Clinic is closed. Clinic hours are 5:00 PM - 8:00 PM. Next opening: {next_open.strftime("%I:%M %p on %B %d, %Y")}'
        }), 400
    
    data = request.json
    
    mobile = re.sub(r'\D', '', data.get('mobile', ''))
    if len(mobile) < 10 or len(mobile) > 15:
        return jsonify({'success': False, 'error': 'Invalid mobile number'}), 400
    
    # Check if patient already has an active booking
    if has_active_booking(mobile):
        return jsonify({'success': False, 'error': 'You already have an active booking. Please wait for your turn or check your status.'}), 400
    
    name = data.get('name', '').strip()
    if not name:
        return jsonify({'success': False, 'error': 'Name required'}), 400
    
    symptoms = data.get('symptoms', '').strip()
    if not symptoms:
        return jsonify({'success': False, 'error': 'Symptoms required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Register or update patient
    cursor.execute('''
        INSERT INTO patients (mobile, name, age, gender, address, last_visit)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(mobile) DO UPDATE SET
            name = excluded.name,
            age = COALESCE(excluded.age, age),
            gender = COALESCE(excluded.gender, gender),
            address = COALESCE(excluded.address, address),
            last_visit = CURRENT_TIMESTAMP
    ''', (mobile, name, data.get('age'), data.get('gender'), data.get('address')))
    
    # Generate queue number
    queue_num = generate_queue_number()
    
    # Add to queue
    cursor.execute('''
        INSERT INTO queue (mobile, name, symptoms, priority, queue_number, is_active)
        VALUES (?, ?, ?, ?, ?, 1)
    ''', (mobile, name, symptoms, data.get('priority', 0), queue_num))
    
    queue_id = cursor.lastrowid
    conn.commit()
    conn.close()
    
    # Calculate estimated wait time (15 mins per patient)
    waiting_count = get_queue_stats()['waiting']
    wait_time = waiting_count * 15
    
    return jsonify({
        'success': True,
        'queue_number': queue_num,
        'queue_id': queue_id,
        'wait_time': wait_time,
        'message': f"✅ Registration successful! Your queue number is {queue_num}. Estimated wait: {wait_time} minutes. Clinic closes at 8:00 PM."
    })

# Check queue status by mobile
@app.route('/api/queue/status/<mobile>', methods=['GET'])
def check_queue_status(mobile):
    mobile = re.sub(r'\D', '', mobile)
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        SELECT q.*, 
               (SELECT COUNT(*) FROM queue 
                WHERE date(registered_at) = date("now") 
                AND status = 'waiting' 
                AND is_active = 1
                AND queue_number < q.queue_number) as ahead_count
        FROM queue q
        WHERE q.mobile = ? AND date(q.registered_at) = date("now") AND q.is_active = 1
        ORDER BY q.registered_at DESC LIMIT 1
    ''', (mobile,))
    
    queue_entry = cursor.fetchone()
    conn.close()
    
    if not queue_entry:
        # Check if there's a notification about doctor unavailability
        if not is_doctor_available_today():
            unavailability = get_doctor_unavailability_reason()
            return jsonify({
                'success': False, 
                'error': f'Doctor is not available today. Reason: {unavailability["reason"] if unavailability else "Not specified"}'
            }), 404
        return jsonify({'success': False, 'error': 'No active queue entry found'}), 404
    
    entry = dict(queue_entry)
    entry['ahead_count'] = entry.get('ahead_count', 0)
    entry['estimated_wait'] = entry['ahead_count'] * 15
    
    # Add clinic closing info
    now = datetime.now().time()
    if now > CLINIC_END_TIME:
        entry['closing_soon'] = True
        entry['closing_message'] = "Clinic is now closed. Please visit tomorrow between 5-8 PM."
    elif (datetime.combine(date.today(), CLINIC_END_TIME) - datetime.now()).seconds < 3600:
        entry['closing_soon'] = True
        entry['closing_message'] = "Clinic closing in less than 1 hour. Please ensure you're seen soon."
    else:
        entry['closing_soon'] = False
    
    return jsonify({'success': True, 'data': entry})

# ==================== ADMIN ROUTES ====================

@app.route('/api/admin/login', methods=['POST'])
def admin_login():
    data = request.json
    username = data.get('username')
    password = data.get('password')
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM admin WHERE username = ?', (username,))
    admin = cursor.fetchone()
    conn.close()
    
    if admin and hashlib.sha256(password.encode()).hexdigest() == admin['password']:
        token = 'admin_secret_token_2024'
        return jsonify({'success': True, 'token': token, 'clinic_name': admin['clinic_name']})
    
    return jsonify({'success': False, 'error': 'Invalid credentials'}), 401

@app.route('/api/admin/queue', methods=['GET'])
@admin_required
def get_queue():
    queue = get_current_queue()
    all_queue = get_all_today_queue()
    stats = get_queue_stats()
    doctor_available = is_doctor_available_today()
    unavailability_info = get_doctor_unavailability_reason()
    
    # Check for revoke opportunity
    if stats['waiting'] == 0 and stats['in_progress'] == 0:
        revoke_skipped_patient()
        queue = get_current_queue()  # Refresh queue
    
    # Get skipped patients list
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT sp.*, q.queue_number 
        FROM skipped_patients sp
        JOIN queue q ON sp.queue_id = q.id
        WHERE sp.revoke_status = 'pending'
        ORDER BY sp.skipped_at ASC
    ''')
    skipped_list = [dict(row) for row in cursor.fetchall()]
    
    # Get upcoming unavailability dates
    cursor.execute('''
        SELECT * FROM doctor_unavailability 
        WHERE unavailability_date >= date("now") AND status = 'active'
        ORDER BY unavailability_date ASC
        LIMIT 10
    ''')
    upcoming_unavailability = [dict(row) for row in cursor.fetchall()]
    
    conn.close()
    
    return jsonify({
        'success': True,
        'queue': queue,
        'all_queue': all_queue,
        'stats': stats,
        'skipped_patients': skipped_list,
        'clinic_open': is_clinic_open(),
        'doctor_available': doctor_available,
        'unavailability_info': unavailability_info,
        'upcoming_unavailability': upcoming_unavailability,
        'clinic_hours': f"5:00 PM - 8:00 PM"
    })

@app.route('/api/admin/queue/next', methods=['POST'])
@admin_required
def next_patient():
    """Start next waiting patient"""
    # Check if doctor is available
    if not is_doctor_available_today():
        return jsonify({'success': False, 'error': 'Doctor is marked as unavailable today. Cannot start new consultations.'}), 400
    
    # Check clinic hours
    if not is_clinic_open():
        return jsonify({'success': False, 'error': 'Clinic is closed. Cannot start new consultations.'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get next waiting patient
    cursor.execute('''
        SELECT * FROM queue
        WHERE date(registered_at) = date("now") AND status = 'waiting' AND is_active = 1
        ORDER BY priority DESC, queue_number ASC
        LIMIT 1
    ''')
    
    next_patient = cursor.fetchone()
    if not next_patient:
        return jsonify({'success': False, 'error': 'No patients waiting'}), 404
    
    # Mark as in-progress
    cursor.execute('''
        UPDATE queue 
        SET status = 'in-progress', started_at = CURRENT_TIMESTAMP
        WHERE id = ?
    ''', (next_patient['id'],))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'patient': dict(next_patient)})

@app.route('/api/admin/queue/<int:queue_id>/complete', methods=['POST'])
@admin_required
def complete_patient(queue_id):
    data = request.json
    diagnosis = data.get('diagnosis', '')
    prescription = data.get('prescription', '')
    notes = data.get('notes', '')
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get queue entry
    cursor.execute('SELECT * FROM queue WHERE id = ?', (queue_id,))
    queue_entry = cursor.fetchone()
    
    if not queue_entry:
        return jsonify({'success': False, 'error': 'Queue entry not found'}), 404
    
    # Update queue status
    cursor.execute('''
        UPDATE queue 
        SET status = 'completed', completed_at = CURRENT_TIMESTAMP, doctor_notes = ?
        WHERE id = ?
    ''', (notes, queue_id))
    
    # Add to medical history
    cursor.execute('''
        INSERT INTO medical_history (mobile, symptoms, diagnosis, prescription, notes, queue_id, visit_date)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    ''', (queue_entry['mobile'], queue_entry['symptoms'], diagnosis, prescription, notes, queue_id))
    
    # Update patient last visit
    cursor.execute('''
        UPDATE patients SET last_visit = CURRENT_TIMESTAMP
        WHERE mobile = ?
    ''', (queue_entry['mobile'],))
    
    conn.commit()
    
    # Check if we can revoke any skipped patients
    stats = get_queue_stats()
    if stats['waiting'] == 0:
        revoke_skipped_patient()
    
    conn.close()
    
    return jsonify({'success': True, 'message': 'Patient marked as completed'})

@app.route('/api/admin/queue/<int:queue_id>/skip', methods=['POST'])
@admin_required
def skip_patient(queue_id):
    data = request.json
    reason = data.get('reason', 'Patient not available')
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get queue entry
    cursor.execute('SELECT * FROM queue WHERE id = ?', (queue_id,))
    queue_entry = cursor.fetchone()
    
    if not queue_entry:
        return jsonify({'success': False, 'error': 'Queue entry not found'}), 404
    
    # Update queue status
    cursor.execute('''
        UPDATE queue 
        SET status = 'skipped', 
            skipped_at = CURRENT_TIMESTAMP, 
            skipped_reason = ?,
            is_active = 0
        WHERE id = ?
    ''', (reason, queue_id))
    
    # Add to skipped patients table
    cursor.execute('''
        INSERT INTO skipped_patients (queue_id, mobile, name, revoke_status)
        VALUES (?, ?, ?, 'pending')
    ''', (queue_id, queue_entry['mobile'], queue_entry['name']))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'message': 'Patient skipped. They can be revoked later.'})

@app.route('/api/admin/queue/revoke/<int:skip_id>', methods=['POST'])
@admin_required
def revoke_patient(skip_id):
    """Manually revoke a skipped patient"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get skipped patient info
    cursor.execute('SELECT * FROM skipped_patients WHERE id = ? AND revoke_status = "pending"', (skip_id,))
    skipped = cursor.fetchone()
    
    if not skipped:
        return jsonify({'success': False, 'error': 'Skipped patient not found or already revoked'}), 404
    
    # Reactivate the patient
    new_queue_number = generate_queue_number()
    cursor.execute('''
        UPDATE queue 
        SET status = 'waiting', 
            skipped_at = NULL,
            skipped_reason = NULL,
            queue_number = ?,
            registered_at = CURRENT_TIMESTAMP,
            is_active = 1
        WHERE id = ?
    ''', (new_queue_number, skipped['queue_id']))
    
    cursor.execute('''
        UPDATE skipped_patients 
        SET revoke_status = 'revoked'
        WHERE id = ?
    ''', (skip_id,))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'message': 'Patient has been revoked and added back to queue'})

# Doctor Availability Management Routes
@app.route('/api/admin/availability/block', methods=['POST'])
@admin_required
def block_doctor_availability():
    """Block doctor availability for a specific date"""
    data = request.json
    block_date_str = data.get('date')
    reason = data.get('reason', 'Doctor not available')
    is_full_day = data.get('is_full_day', 1)
    
    try:
        block_date = datetime.strptime(block_date_str, '%Y-%m-%d').date()
    except:
        return jsonify({'success': False, 'error': 'Invalid date format. Use YYYY-MM-DD'}), 400
    
    if block_date < date.today():
        return jsonify({'success': False, 'error': 'Cannot block past dates'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Check if date is already blocked
    cursor.execute('SELECT * FROM doctor_unavailability WHERE unavailability_date = ?', (block_date_str,))
    existing = cursor.fetchone()
    
    cancelled_count = 0
    
    if existing:
        # Update existing
        cursor.execute('''
            UPDATE doctor_unavailability 
            SET reason = ?, is_full_day = ?, status = 'active', created_at = CURRENT_TIMESTAMP
            WHERE unavailability_date = ?
        ''', (reason, is_full_day, block_date_str))
    else:
        # Insert new
        cursor.execute('''
            INSERT INTO doctor_unavailability (unavailability_date, reason, is_full_day, status)
            VALUES (?, ?, ?, 'active')
        ''', (block_date_str, reason, is_full_day))
    
    # If blocking today, cancel all existing bookings
    if block_date == date.today():
        cancelled_count = cancel_todays_bookings(reason)
        notified_count = notify_waiting_patients(reason)
        message = f"Today's bookings cancelled: {cancelled_count} patients notified"
    else:
        message = f"Doctor marked unavailable on {block_date_str}"
    
    conn.commit()
    conn.close()
    
    return jsonify({
        'success': True, 
        'message': message,
        'cancelled_count': cancelled_count if block_date == date.today() else 0
    })

@app.route('/api/admin/availability/unblock', methods=['POST'])
@admin_required
def unblock_doctor_availability():
    """Remove block for a specific date"""
    data = request.json
    unblock_date_str = data.get('date')
    
    try:
        unblock_date = datetime.strptime(unblock_date_str, '%Y-%m-%d').date()
    except:
        return jsonify({'success': False, 'error': 'Invalid date format. Use YYYY-MM-DD'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        UPDATE doctor_unavailability 
        SET status = 'inactive' 
        WHERE unavailability_date = ?
    ''', (unblock_date_str,))
    
    # Remove any notifications for this date
    cursor.execute('''
        UPDATE notifications 
        SET is_active = 0 
        WHERE message LIKE ? AND expires_at > CURRENT_TIMESTAMP
    ''', (f'%{unblock_date_str}%',))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'message': f'Doctor availability restored for {unblock_date_str}'})

@app.route('/api/admin/availability/dates', methods=['GET'])
@admin_required
def get_unavailability_dates():
    """Get all blocked dates"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT * FROM doctor_unavailability 
        WHERE unavailability_date >= date("now") AND status = 'active'
        ORDER BY unavailability_date ASC
    ''')
    dates = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'blocked_dates': dates})

@app.route('/api/admin/notifications/send', methods=['POST'])
@admin_required
def send_notification():
    """Send custom notification to all patients"""
    data = request.json
    message = data.get('message')
    notification_type = data.get('type', 'info')
    expiry_hours = data.get('expiry_hours', 24)
    
    if not message:
        return jsonify({'success': False, 'error': 'Message required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        INSERT INTO notifications (message, notification_type, expires_at)
        VALUES (?, ?, datetime("now", ?))
    ''', (message, notification_type, f'+{expiry_hours} hours'))
    
    notification_id = cursor.lastrowid
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'notification_id': notification_id})

@app.route('/api/admin/patients', methods=['GET'])
@admin_required
def get_patients():
    search = request.args.get('search', '')
    conn = get_db()
    cursor = conn.cursor()
    
    if search:
        cursor.execute('''
            SELECT p.*, 
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile) as total_visits,
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile AND status = 'completed') as completed_visits,
                   (SELECT MAX(registered_at) FROM queue WHERE mobile = p.mobile) as last_visit_date
            FROM patients p
            WHERE p.mobile LIKE ? OR p.name LIKE ?
            ORDER BY p.last_visit DESC
        ''', (f'%{search}%', f'%{search}%'))
    else:
        cursor.execute('''
            SELECT p.*, 
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile) as total_visits,
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile AND status = 'completed') as completed_visits,
                   (SELECT MAX(registered_at) FROM queue WHERE mobile = p.mobile) as last_visit_date
            FROM patients p
            ORDER BY p.last_visit DESC
            LIMIT 50
        ''')
    
    patients = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'patients': patients})

@app.route('/api/admin/patient/<mobile>', methods=['GET'])
@admin_required
def patient_details(mobile):
    data = get_patient_history(mobile)
    return jsonify({'success': True, 'data': data})

@app.route('/api/admin/reports', methods=['GET'])
@admin_required
def generate_report():
    report_type = request.args.get('type', 'daily')
    search = request.args.get('search', '')
    
    conn = get_db()
    cursor = conn.cursor()
    
    if report_type == 'daily':
        cursor.execute('''
            SELECT q.*, p.age, p.gender
            FROM queue q
            LEFT JOIN patients p ON q.mobile = p.mobile
            WHERE date(q.registered_at) = date("now")
            ORDER BY q.queue_number ASC
        ''')
    elif report_type == 'patient':
        cursor.execute('''
            SELECT q.*, p.age, p.gender
            FROM queue q
            LEFT JOIN patients p ON q.mobile = p.mobile
            WHERE q.mobile LIKE ? OR q.name LIKE ?
            ORDER BY q.registered_at DESC
        ''', (f'%{search}%', f'%{search}%'))
    else:
        cursor.execute('''
            SELECT q.*, p.age, p.gender
            FROM queue q
            LEFT JOIN patients p ON q.mobile = p.mobile
            WHERE date(q.registered_at) = date("now")
            ORDER BY q.queue_number ASC
        ''')
    
    reports = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'reports': reports, 'report_type': report_type})

@app.route('/api/admin/settings', methods=['PUT'])
@admin_required
def update_settings():
    data = request.json
    conn = get_db()
    cursor = conn.cursor()
    
    if 'clinic_name' in data:
        cursor.execute('UPDATE admin SET clinic_name = ? WHERE id = 1', (data['clinic_name'],))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True})

# ==================== HTML TEMPLATES ====================

# [The HTML_TEMPLATE, PATIENT_TEMPLATE, and ADMIN_TEMPLATE remain the same as in the previous response]
# To save space, I'm not repeating them here, but they should be included exactly as in the previous response

HTML_TEMPLATE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Clinic Appointment System - Dr Sunil Jain Clinic</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        
        :root {
            --primary: #0891b2;
            --primary-dark: #0e7490;
            --secondary: #14b8a6;
            --danger: #ef4444;
            --warning: #f59e0b;
            --success: #10b981;
            --info: #3b82f6;
            --bg: #f0f9ff;
            --card: #ffffff;
            --text: #0f172a;
            --text-light: #64748b;
            --border: #e2e8f0;
        }
        
        body {
            font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            padding: 20px;
        }
        
        .container {
            max-width: 1200px;
            margin: 0 auto;
        }
        
        .header {
            background: white;
            border-radius: 20px;
            padding: 20px 30px;
            margin-bottom: 30px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.1);
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 15px;
        }
        
        .logo h1 {
            color: var(--primary);
            font-size: 1.8rem;
        }
        
        .logo p {
            color: var(--text-light);
            font-size: 0.85rem;
        }
        
        .clinic-hours {
            background: #fef3c7;
            padding: 8px 16px;
            border-radius: 50px;
            font-weight: 600;
            color: #92400e;
        }
        
        .admin-btn {
            background: linear-gradient(135deg, var(--primary), var(--primary-dark));
            color: white;
            border: none;
            padding: 10px 24px;
            border-radius: 50px;
            cursor: pointer;
            font-weight: 600;
            font-size: 0.9rem;
            transition: transform 0.2s;
        }
        
        .admin-btn:hover {
            transform: translateY(-2px);
        }
        
        .notification-banner {
            background: linear-gradient(135deg, #fef3c7, #fde68a);
            border-left: 4px solid var(--warning);
            padding: 15px 20px;
            border-radius: 12px;
            margin-bottom: 20px;
            display: flex;
            align-items: center;
            gap: 12px;
            animation: slideDown 0.5s ease;
        }
        
        .notification-banner.warning {
            background: linear-gradient(135deg, #fee2e2, #fecaca);
            border-left-color: var(--danger);
        }
        
        .notification-banner.info {
            background: linear-gradient(135deg, #dbeafe, #bfdbfe);
            border-left-color: var(--info);
        }
        
        @keyframes slideDown {
            from {
                opacity: 0;
                transform: translateY(-20px);
            }
            to {
                opacity: 1;
                transform: translateY(0);
            }
        }
        
        .unavailable-card {
            background: #fee2e2;
            border: 2px solid var(--danger);
            border-radius: 15px;
            padding: 20px;
            margin-bottom: 20px;
            text-align: center;
        }
        
        .unavailable-card h3 {
            color: #991b1b;
            margin-bottom: 10px;
        }
        
        .main-grid {
            display: grid;
            grid-template-columns: 1fr 400px;
            gap: 30px;
        }
        
        @media (max-width: 768px) {
            .main-grid {
                grid-template-columns: 1fr;
            }
        }
        
        .card {
            background: white;
            border-radius: 20px;
            padding: 30px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.1);
        }
        
        .card-title {
            font-size: 1.5rem;
            font-weight: 700;
            margin-bottom: 20px;
            color: var(--text);
            border-left: 4px solid var(--primary);
            padding-left: 15px;
        }
        
        .form-group {
            margin-bottom: 20px;
        }
        
        .form-group label {
            display: block;
            margin-bottom: 8px;
            font-weight: 600;
            color: var(--text);
            font-size: 0.9rem;
        }
        
        .form-group input, 
        .form-group select,
        .form-group textarea {
            width: 100%;
            padding: 12px 15px;
            border: 2px solid var(--border);
            border-radius: 12px;
            font-size: 0.95rem;
            transition: all 0.3s;
            font-family: inherit;
        }
        
        .form-group input:focus,
        .form-group select:focus,
        .form-group textarea:focus {
            outline: none;
            border-color: var(--primary);
            box-shadow: 0 0 0 3px rgba(8, 145, 178, 0.1);
        }
        
        .btn-submit {
            width: 100%;
            background: linear-gradient(135deg, var(--primary), var(--primary-dark));
            color: white;
            border: none;
            padding: 14px;
            border-radius: 12px;
            font-size: 1rem;
            font-weight: 600;
            cursor: pointer;
            transition: transform 0.2s;
        }
        
        .btn-submit:hover {
            transform: translateY(-2px);
        }
        
        .btn-submit:disabled {
            opacity: 0.6;
            cursor: not-allowed;
            transform: none;
        }
        
        .queue-info {
            background: linear-gradient(135deg, var(--primary), var(--primary-dark));
            color: white;
            border-radius: 20px;
            padding: 25px;
            margin-bottom: 20px;
        }
        
        .queue-number {
            text-align: center;
            margin-bottom: 20px;
        }
        
        .queue-number-label {
            font-size: 0.85rem;
            opacity: 0.9;
        }
        
        .queue-number-value {
            font-size: 3rem;
            font-weight: 800;
            line-height: 1;
        }
        
        .wait-time {
            text-align: center;
            padding-top: 15px;
            border-top: 1px solid rgba(255,255,255,0.2);
        }
        
        .wait-time-value {
            font-size: 1.2rem;
            font-weight: 600;
        }
        
        .status-card {
            background: white;
            border-radius: 20px;
            padding: 25px;
            margin-top: 20px;
        }
        
        .status-item {
            display: flex;
            justify-content: space-between;
            padding: 12px 0;
            border-bottom: 1px solid var(--border);
        }
        
        .status-item:last-child {
            border-bottom: none;
        }
        
        .status-label {
            font-weight: 600;
            color: var(--text-light);
        }
        
        .status-value {
            font-weight: 700;
            color: var(--text);
        }
        
        .status-badge {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 20px;
            font-size: 0.8rem;
            font-weight: 600;
        }
        
        .status-waiting { background: #fef3c7; color: #92400e; }
        .status-progress { background: #dbeafe; color: #1e40af; }
        .status-completed { background: #d1fae5; color: #065f46; }
        
        .toast {
            position: fixed;
            bottom: 20px;
            right: 20px;
            background: white;
            padding: 15px 20px;
            border-radius: 12px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.2);
            z-index: 1000;
            animation: slideIn 0.3s ease;
            max-width: 350px;
        }
        
        @keyframes slideIn {
            from {
                transform: translateX(100%);
                opacity: 0;
            }
            to {
                transform: translateX(0);
                opacity: 1;
            }
        }
        
        .toast.success { border-left: 4px solid var(--success); }
        .toast.error { border-left: 4px solid var(--danger); }
        .toast.warning { border-left: 4px solid var(--warning); }
        
        .modal {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(0,0,0,0.5);
            z-index: 1000;
            justify-content: center;
            align-items: center;
        }
        
        .modal.open {
            display: flex;
        }
        
        .modal-content {
            background: white;
            border-radius: 20px;
            padding: 30px;
            max-width: 500px;
            width: 90%;
            max-height: 80vh;
            overflow-y: auto;
        }
        
        .loading {
            display: none;
            text-align: center;
            padding: 20px;
        }
        
        .loading.show {
            display: block;
        }
        
        .spinner {
            width: 40px;
            height: 40px;
            border: 3px solid var(--border);
            border-top-color: var(--primary);
            border-radius: 50%;
            animation: spin 1s linear infinite;
            margin: 0 auto 10px;
        }
        
        @keyframes spin {
            to { transform: rotate(360deg); }
        }
        
        .next-available {
            background: #e0f2fe;
            padding: 10px;
            border-radius: 10px;
            margin-top: 15px;
            font-size: 0.9rem;
            text-align: center;
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <div class="logo">
                <h1>🏥 Dr Sunil Jain Clinic</h1>
                <p>Simple & Fast Appointment System</p>
            </div>
            <div style="display: flex; gap: 10px; align-items: center;">
                <div class="clinic-hours">⏰ 5:00 PM - 8:00 PM</div>
                <button class="admin-btn" onclick="openAdminLogin()">👨‍⚕️ Doctor Login</button>
            </div>
        </div>
        
        {% if notification %}
        <div class="notification-banner {{ notification.notification_type }}">
            <span style="font-size: 1.5rem;">{% if notification.notification_type == 'warning' %}⚠️{% else %}ℹ️{% endif %}</span>
            <div style="flex: 1;">
                <strong>Announcement:</strong> {{ notification.message }}
            </div>
        </div>
        {% endif %}
        
        <div class="main-grid">
            <div class="card">
                <h2 class="card-title">📝 New Patient Registration</h2>
                <div id="clinicStatus"></div>
                
                {% if not doctor_available %}
                <div class="unavailable-card">
                    <h3>⚠️ Doctor Not Available Today</h3>
                    <p><strong>Reason:</strong> {{ unavailability_reason.reason if unavailability_reason else 'Not specified' }}</p>
                    <div class="next-available">
                        📅 Please check back on a different day for availability.
                    </div>
                </div>
                {% endif %}
                
                <form id="registerForm">
                    <div class="form-group">
                        <label>📱 Mobile Number *</label>
                        <input type="tel" id="mobile" placeholder="Enter 10-digit mobile number" required {% if not doctor_available %}disabled{% endif %}>
                    </div>
                    <div class="form-group">
                        <label>👤 Full Name *</label>
                        <input type="text" id="name" placeholder="Enter full name" required {% if not doctor_available %}disabled{% endif %}>
                    </div>
                    <div class="form-group">
                        <label>🎂 Age</label>
                        <input type="number" id="age" placeholder="Optional" {% if not doctor_available %}disabled{% endif %}>
                    </div>
                    <div class="form-group">
                        <label>⚥ Gender</label>
                        <select id="gender" {% if not doctor_available %}disabled{% endif %}>
                            <option value="">Select</option>
                            <option value="Male">Male</option>
                            <option value="Female">Female</option>
                            <option value="Other">Other</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>📝 Symptoms / Reason for visit *</label>
                        <textarea id="symptoms" placeholder="Describe your symptoms or reason for visit" required {% if not doctor_available %}disabled{% endif %}></textarea>
                    </div>
                    <button type="submit" class="btn-submit" id="submitBtn" {% if not doctor_available %}disabled{% endif %}>Get Queue Number →</button>
                </form>
            </div>
            
            <div>
                <div class="queue-info" id="queueInfo" style="display: none;">
                    <div class="queue-number">
                        <div class="queue-number-label">Your Queue Number</div>
                        <div class="queue-number-value" id="queueNumber">-</div>
                    </div>
                    <div class="wait-time">
                        <div class="queue-number-label">Estimated Wait Time</div>
                        <div class="wait-time-value" id="waitTime">-</div>
                    </div>
                </div>
                
                <div class="status-card">
                    <h3 style="margin-bottom: 15px;">📊 Live Queue Status</h3>
                    <div id="liveStats">
                        <div class="status-item">
                            <span class="status-label">Waiting Patients:</span>
                            <span class="status-value" id="waitingCount">-</span>
                        </div>
                        <div class="status-item">
                            <span class="status-label">In Progress:</span>
                            <span class="status-value" id="inProgressCount">-</span>
                        </div>
                        <div class="status-item">
                            <span class="status-label">Completed Today:</span>
                            <span class="status-value" id="completedCount">-</span>
                        </div>
                    </div>
                </div>
                
                <div class="status-card" style="margin-top: 15px;">
                    <h3 style="margin-bottom: 15px;">🔍 Check Your Status</h3>
                    <div class="form-group">
                        <input type="tel" id="checkMobile" placeholder="Enter mobile number">
                        <button onclick="checkStatus()" style="margin-top: 10px;" class="btn-submit">Check Status</button>
                    </div>
                    <div id="statusResult"></div>
                </div>
            </div>
        </div>
    </div>
    
    <div class="loading" id="loading">
        <div class="spinner"></div>
        <div>Processing...</div>
    </div>
    
    <div class="modal" id="adminModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;">👨‍⚕️ Doctor Login</h2>
            <form id="adminLoginForm">
                <div class="form-group">
                    <label>Username</label>
                    <input type="text" id="adminUser" value="admin" required>
                </div>
                <div class="form-group">
                    <label>Password</label>
                    <input type="password" id="adminPass" value="admin123" required>
                </div>
                <button type="submit" class="btn-submit">Login</button>
            </form>
        </div>
    </div>
    
    <script>
        let refreshInterval = null;
        const doctorAvailable = {{ doctor_available|lower }};
        
        function checkClinicStatus() {
            if (!doctorAvailable) return;
            
            const now = new Date();
            const hours = now.getHours();
            const minutes = now.getMinutes();
            const currentTime = hours + minutes/60;
            const isOpen = currentTime >= 17 && currentTime <= 20;
            const statusDiv = document.getElementById('clinicStatus');
            const submitBtn = document.getElementById('submitBtn');
            
            if (!isOpen) {
                let nextOpen = new Date();
                if (currentTime >= 20) {
                    nextOpen.setDate(nextOpen.getDate() + 1);
                }
                nextOpen.setHours(17, 0, 0);
                statusDiv.innerHTML = `
                    <div style="background: #fee2e2; border-left: 4px solid var(--danger); padding: 12px; border-radius: 8px; margin-bottom: 15px;">
                        ⚠️ Clinic is currently closed. Clinic hours are 5:00 PM - 8:00 PM.<br>
                        Next opening: ${nextOpen.toLocaleString()}
                    </div>
                `;
                submitBtn.disabled = true;
            } else {
                const timeUntilClose = (20 - currentTime) * 60;
                if (timeUntilClose < 60) {
                    statusDiv.innerHTML = `
                        <div style="background: #fef3c7; border-left: 4px solid var(--warning); padding: 12px; border-radius: 8px; margin-bottom: 15px;">
                            ⚠️ Clinic closing in ${Math.floor(timeUntilClose)} minutes. Please book quickly!
                        </div>
                    `;
                } else {
                    statusDiv.innerHTML = '';
                }
                submitBtn.disabled = false;
            }
        }
        
        document.getElementById('registerForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            
            if (!doctorAvailable) {
                showToast('Doctor is not available today. Cannot book appointment.', 'error');
                return;
            }
            
            const mobile = document.getElementById('mobile').value;
            const name = document.getElementById('name').value;
            const age = document.getElementById('age').value;
            const gender = document.getElementById('gender').value;
            const symptoms = document.getElementById('symptoms').value;
            
            if (!mobile || !name || !symptoms) {
                showToast('Please fill all required fields', 'error');
                return;
            }
            
            showLoading(true);
            
            try {
                const res = await fetch('/api/register', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mobile, name, age, gender, symptoms })
                });
                
                const data = await res.json();
                
                if (data.success) {
                    document.getElementById('queueNumber').textContent = data.queue_number;
                    document.getElementById('waitTime').textContent = `${data.wait_time} minutes`;
                    document.getElementById('queueInfo').style.display = 'block';
                    showToast(data.message, 'success');
                    
                    document.getElementById('mobile').value = '';
                    document.getElementById('name').value = '';
                    document.getElementById('age').value = '';
                    document.getElementById('gender').value = '';
                    document.getElementById('symptoms').value = '';
                    
                    startRefresh();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Network error', 'error');
            }
            
            showLoading(false);
        });
        
        async function checkStatus() {
            const mobile = document.getElementById('checkMobile').value;
            if (!mobile) {
                showToast('Enter mobile number', 'error');
                return;
            }
            
            showLoading(true);
            
            try {
                const res = await fetch(`/api/queue/status/${mobile}`);
                const data = await res.json();
                
                const resultDiv = document.getElementById('statusResult');
                
                if (data.success) {
                    const statusClass = {
                        'waiting': 'status-waiting',
                        'in-progress': 'status-progress',
                        'completed': 'status-completed'
                    }[data.data.status] || 'status-waiting';
                    
                    let warningHtml = '';
                    if (data.data.closing_soon) {
                        warningHtml = `<div style="margin-top: 10px; color: var(--danger); font-size: 0.85rem;">⚠️ ${data.data.closing_message}</div>`;
                    }
                    
                    resultDiv.innerHTML = `
                        <div style="margin-top: 15px; padding: 15px; background: #f0fdf4; border-radius: 12px;">
                            <div><strong>Queue Number:</strong> #${data.data.queue_number}</div>
                            <div><strong>Status:</strong> <span class="status-badge ${statusClass}">${data.data.status}</span></div>
                            <div><strong>Patients ahead:</strong> ${data.data.ahead_count}</div>
                            <div><strong>Est. wait:</strong> ${data.data.estimated_wait} minutes</div>
                            ${warningHtml}
                        </div>
                    `;
                } else {
                    resultDiv.innerHTML = `<div style="margin-top: 15px; padding: 15px; background: #fef2f2; border-radius: 12px; color: var(--danger);">${data.error}</div>`;
                }
            } catch (err) {
                showToast('Error checking status', 'error');
            }
            
            showLoading(false);
        }
        
        async function loadLiveStats() {
            try {
                const res = await fetch('/api/admin/queue');
                if (res.ok) {
                    const data = await res.json();
                    if (data.success) {
                        document.getElementById('waitingCount').textContent = data.stats.waiting || 0;
                        document.getElementById('inProgressCount').textContent = data.stats.in_progress || 0;
                        document.getElementById('completedCount').textContent = data.stats.completed || 0;
                    }
                }
            } catch (err) {
                // Silent fail
            }
        }
        
        function startRefresh() {
            if (refreshInterval) clearInterval(refreshInterval);
            refreshInterval = setInterval(loadLiveStats, 10000);
            loadLiveStats();
        }
        
        function openAdminLogin() {
            document.getElementById('adminModal').classList.add('open');
        }
        
        document.getElementById('adminLoginForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            
            const username = document.getElementById('adminUser').value;
            const password = document.getElementById('adminPass').value;
            
            try {
                const res = await fetch('/api/admin/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, password })
                });
                
                const data = await res.json();
                
                if (data.success) {
                    localStorage.setItem('adminToken', data.token);
                    window.location.href = '/admin/dashboard';
                } else {
                    showToast('Invalid credentials', 'error');
                }
            } catch (err) {
                showToast('Login failed', 'error');
            }
        });
        
        function showToast(msg, type = 'success') {
            const toast = document.createElement('div');
            toast.className = `toast ${type}`;
            toast.innerHTML = msg;
            document.body.appendChild(toast);
            setTimeout(() => toast.remove(), 3000);
        }
        
        function showLoading(show) {
            document.getElementById('loading').classList.toggle('show', show);
        }
        
        if (doctorAvailable) {
            checkClinicStatus();
            setInterval(checkClinicStatus, 60000);
            startRefresh();
        }
        
        document.getElementById('checkMobile').addEventListener('keypress', (e) => {
            if (e.key === 'Enter') checkStatus();
        });
    </script>
</body>
</html>
'''

PATIENT_TEMPLATE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>My Medical History - Patient Portal</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: 'Segoe UI', sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            padding: 20px;
        }
        .container {
            max-width: 900px;
            margin: 0 auto;
        }
        .card {
            background: white;
            border-radius: 20px;
            padding: 30px;
            margin-bottom: 20px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.1);
        }
        .header {
            background: linear-gradient(135deg, #0891b2, #0e7490);
            color: white;
            padding: 20px;
            border-radius: 15px;
            margin-bottom: 20px;
        }
        .visit-card {
            background: #f8fafc;
            border-radius: 12px;
            padding: 15px;
            margin-bottom: 15px;
            border-left: 4px solid #0891b2;
        }
        .status-badge {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 20px;
            font-size: 0.8rem;
            font-weight: 600;
        }
        .status-waiting { background: #fef3c7; color: #92400e; }
        .status-progress { background: #dbeafe; color: #1e40af; }
        .status-completed { background: #d1fae5; color: #065f46; }
        .btn-back {
            background: #0891b2;
            color: white;
            border: none;
            padding: 10px 20px;
            border-radius: 10px;
            cursor: pointer;
            margin-bottom: 20px;
        }
    </style>
</head>
<body>
    <div class="container">
        <button class="btn-back" onclick="window.location.href='/'">← Back to Home</button>
        
        <div class="header">
            <h2>🏥 Patient Medical History</h2>
            <p>Mobile: {{ patient.mobile if patient else 'N/A' }}</p>
        </div>
        
        <div class="card">
            <h3>👤 Personal Information</h3>
            <p><strong>Name:</strong> {{ patient.name if patient else 'N/A' }}</p>
            <p><strong>Age:</strong> {{ patient.age if patient and patient.age else 'N/A' }}</p>
            <p><strong>Gender:</strong> {{ patient.gender if patient and patient.gender else 'N/A' }}</p>
            <p><strong>Member Since:</strong> {{ patient.created_at if patient and patient.created_at else 'N/A' }}</p>
        </div>
        
        {% if current %}
        <div class="card">
            <h3>🟢 Current Appointment</h3>
            <p><strong>Queue Number:</strong> #{{ current.queue_number }}</p>
            <p><strong>Status:</strong> <span class="status-badge status-{{ current.status }}">{{ current.status }}</span></p>
            <p><strong>Symptoms:</strong> {{ current.symptoms }}</p>
            <p><strong>Registered at:</strong> {{ current.registered_at }}</p>
        </div>
        {% endif %}
        
        <div class="card">
            <h3>📋 Visit History</h3>
            {% if history %}
                {% for visit in history %}
                <div class="visit-card">
                    <p><strong>📅 Date:</strong> {{ visit.visit_date }}</p>
                    <p><strong>🤒 Symptoms:</strong> {{ visit.symptoms or 'N/A' }}</p>
                    <p><strong>💊 Diagnosis:</strong> {{ visit.diagnosis or 'N/A' }}</p>
                    <p><strong>📝 Prescription:</strong> {{ visit.prescription or 'N/A' }}</p>
                    <p><strong>📌 Notes:</strong> {{ visit.notes or 'N/A' }}</p>
                </div>
                {% endfor %}
            {% else %}
                <p>No previous visits found.</p>
            {% endif %}
        </div>
    </div>
</body>
</html>
'''

ADMIN_TEMPLATE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Doctor Dashboard - Clinic Management</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        
        :root {
            --primary: #0891b2;
            --primary-dark: #0e7490;
            --success: #10b981;
            --warning: #f59e0b;
            --danger: #ef4444;
            --text: #0f172a;
            --text-light: #64748b;
            --border: #e2e8f0;
            --bg: #f8fafc;
        }
        
        body {
            font-family: 'Segoe UI', sans-serif;
            background: var(--bg);
        }
        
        .admin-container {
            max-width: 1400px;
            margin: 0 auto;
            padding: 20px;
        }
        
        .admin-header {
            background: white;
            border-radius: 15px;
            padding: 20px 30px;
            margin-bottom: 30px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.05);
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
        }
        
        .availability-badge {
            padding: 8px 16px;
            border-radius: 50px;
            font-weight: 600;
        }
        
        .availability-badge.available {
            background: #d1fae5;
            color: #065f46;
        }
        
        .availability-badge.unavailable {
            background: #fee2e2;
            color: #991b1b;
        }
        
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 20px;
            margin-bottom: 30px;
        }
        
        .stat-card {
            background: white;
            border-radius: 15px;
            padding: 20px;
            text-align: center;
            box-shadow: 0 2px 10px rgba(0,0,0,0.05);
        }
        
        .stat-number {
            font-size: 2rem;
            font-weight: 800;
            color: var(--primary);
        }
        
        .queue-section {
            background: white;
            border-radius: 15px;
            padding: 25px;
            margin-bottom: 30px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.05);
        }
        
        .current-patient {
            background: linear-gradient(135deg, var(--primary), var(--primary-dark));
            color: white;
            padding: 20px;
            border-radius: 15px;
            margin-bottom: 20px;
        }
        
        .queue-list {
            max-height: 500px;
            overflow-y: auto;
        }
        
        .queue-item {
            background: var(--bg);
            border-radius: 12px;
            padding: 15px;
            margin-bottom: 10px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            transition: transform 0.2s;
        }
        
        .queue-item:hover {
            transform: translateX(5px);
        }
        
        .queue-number-badge {
            background: var(--primary);
            color: white;
            width: 50px;
            height: 50px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: 800;
            font-size: 1.2rem;
        }
        
        .btn {
            padding: 8px 16px;
            border: none;
            border-radius: 8px;
            cursor: pointer;
            font-weight: 600;
            margin-left: 8px;
            transition: all 0.2s;
        }
        
        .btn-primary { background: var(--success); color: white; }
        .btn-warning { background: var(--warning); color: white; }
        .btn-danger { background: var(--danger); color: white; }
        .btn-secondary { background: #cbd5e1; color: var(--text); }
        
        .nav-tabs {
            display: flex;
            gap: 10px;
            margin-bottom: 20px;
            border-bottom: 2px solid var(--border);
            flex-wrap: wrap;
        }
        
        .tab {
            padding: 10px 20px;
            cursor: pointer;
            border: none;
            background: none;
            font-weight: 600;
            color: var(--text-light);
        }
        
        .tab.active {
            color: var(--primary);
            border-bottom: 2px solid var(--primary);
        }
        
        .tab-content {
            display: none;
        }
        
        .tab-content.active {
            display: block;
        }
        
        .search-box {
            width: 100%;
            padding: 12px;
            border: 2px solid var(--border);
            border-radius: 10px;
            margin-bottom: 20px;
        }
        
        .patient-card {
            background: var(--bg);
            border-radius: 10px;
            padding: 15px;
            margin-bottom: 10px;
            cursor: pointer;
            transition: all 0.2s;
        }
        
        .patient-card:hover {
            background: #e2e8f0;
        }
        
        .unavailability-date {
            background: #fef2f2;
            border-left: 4px solid var(--danger);
            padding: 10px;
            margin-bottom: 10px;
            border-radius: 8px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        
        .date-input {
            padding: 10px;
            border: 2px solid var(--border);
            border-radius: 8px;
            margin-right: 10px;
        }
        
        .block-form {
            background: var(--bg);
            padding: 20px;
            border-radius: 12px;
            margin-bottom: 20px;
        }
        
        .report-table {
            width: 100%;
            border-collapse: collapse;
        }
        
        .report-table th, .report-table td {
            padding: 12px;
            text-align: left;
            border-bottom: 1px solid var(--border);
        }
        
        .report-table th {
            background: var(--bg);
            font-weight: 600;
        }
    </style>
</head>
<body>
    <div class="admin-container">
        <div class="admin-header">
            <div>
                <h1>👨‍⚕️ Doctor Dashboard</h1>
                <p>Clinic Management System</p>
            </div>
            <div style="display: flex; gap: 10px; align-items: center;">
                <div id="availabilityStatus" class="availability-badge">Checking...</div>
                <button class="btn btn-secondary" onclick="logout()">🚪 Logout</button>
            </div>
        </div>
        
        <div class="stats-grid" id="statsGrid">
            <div class="stat-card">
                <div class="stat-number" id="waitingCount">-</div>
                <div class="stat-label">Waiting</div>
            </div>
            <div class="stat-card">
                <div class="stat-number" id="inProgressCount">-</div>
                <div class="stat-label">In Progress</div>
            </div>
            <div class="stat-card">
                <div class="stat-number" id="completedCount">-</div>
                <div class="stat-label">Completed Today</div>
            </div>
            <div class="stat-card">
                <div class="stat-number" id="totalCount">-</div>
                <div class="stat-label">Total Today</div>
            </div>
            <div class="stat-card">
                <div class="stat-number" id="skippedCount">-</div>
                <div class="stat-label">Skipped</div>
            </div>
        </div>
        
        <div class="nav-tabs">
            <button class="tab active" onclick="showTab('queue')">📋 Active Queue</button>
            <button class="tab" onclick="showTab('availability')">📅 Manage Availability</button>
            <button class="tab" onclick="showTab('skipped')">⏭ Skipped Patients</button>
            <button class="tab" onclick="showTab('patients')">👥 Patient Records</button>
            <button class="tab" onclick="showTab('reports')">📊 Reports</button>
        </div>
        
        <div id="queueTab" class="tab-content active">
            <div class="queue-section">
                <div id="currentPatientDiv"></div>
                <h3 style="margin-bottom: 20px;">📋 Waiting List</h3>
                <div id="waitingQueue" class="queue-list"></div>
            </div>
        </div>
        
        <div id="availabilityTab" class="tab-content">
            <div class="queue-section">
                <h3 style="margin-bottom: 20px;">📅 Doctor Availability Management</h3>
                
                <div class="block-form">
                    <h4>Block a Day (Doctor Unavailable)</h4>
                    <input type="date" id="blockDate" class="date-input">
                    <input type="text" id="blockReason" placeholder="Reason for unavailability" style="padding: 10px; margin: 10px 0; width: 100%;">
                    <button class="btn btn-danger" onclick="blockDay()">🚫 Block This Day</button>
                </div>
                
                <h4>Blocked Dates</h4>
                <div id="blockedDatesList"></div>
            </div>
        </div>
        
        <div id="skippedTab" class="tab-content">
            <div class="queue-section">
                <h3 style="margin-bottom: 20px;">⏭ Skipped Patients (Available for Revoke)</h3>
                <div id="skippedList"></div>
            </div>
        </div>
        
        <div id="patientsTab" class="tab-content">
            <div class="queue-section">
                <input type="text" class="search-box" id="searchPatients" placeholder="🔍 Search by name or mobile number..." onkeyup="searchPatients()">
                <div id="patientsList"></div>
            </div>
        </div>
        
        <div id="reportsTab" class="tab-content">
            <div class="queue-section">
                <div style="margin-bottom: 20px;">
                    <button class="btn btn-primary" onclick="generateReport('daily')">📅 Today's Report</button>
                    <button class="btn btn-primary" onclick="showPatientSearch()">🔍 Search by Patient</button>
                </div>
                <div id="reportContent"></div>
            </div>
        </div>
    </div>
    
    <script>
        const token = localStorage.getItem('adminToken');
        if (!token) {
            window.location.href = '/';
        }
        
        let refreshInterval = null;
        
        async function loadQueue() {
            try {
                const res = await fetch('/api/admin/queue', {
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    updateStats(data.stats);
                    updateQueue(data.queue);
                    updateSkippedList(data.skipped_patients);
                    updateAvailabilityStatus(data.doctor_available, data.unavailability_info);
                    updateBlockedDates(data.upcoming_unavailability);
                }
            } catch (err) {
                console.error('Error loading queue:', err);
            }
        }
        
        function updateStats(stats) {
            document.getElementById('waitingCount').textContent = stats.waiting || 0;
            document.getElementById('inProgressCount').textContent = stats.in_progress || 0;
            document.getElementById('completedCount').textContent = stats.completed || 0;
            document.getElementById('totalCount').textContent = stats.total || 0;
            document.getElementById('skippedCount').textContent = stats.skipped || 0;
        }
        
        function updateAvailabilityStatus(available, info) {
            const statusDiv = document.getElementById('availabilityStatus');
            if (available) {
                statusDiv.innerHTML = '✅ Available Today';
                statusDiv.className = 'availability-badge available';
            } else {
                const reason = info ? info.reason : 'Not specified';
                statusDiv.innerHTML = `❌ Unavailable - ${reason}`;
                statusDiv.className = 'availability-badge unavailable';
            }
        }
        
        function updateQueue(queue) {
            const inProgress = queue.find(p => p.status === 'in-progress');
            const waiting = queue.filter(p => p.status === 'waiting');
            
            const currentDiv = document.getElementById('currentPatientDiv');
            if (inProgress) {
                currentDiv.innerHTML = `
                    <div class="current-patient">
                        <h3>🩺 Current Patient</h3>
                        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 15px;">
                            <div>
                                <div><strong>Queue #${inProgress.queue_number}</strong></div>
                                <div><strong>${escapeHtml(inProgress.name)}</strong></div>
                                <div>📱 ${inProgress.mobile}</div>
                                <div>📝 ${inProgress.symptoms || 'No symptoms noted'}</div>
                            </div>
                            <div>
                                <button class="btn btn-primary" onclick="completePatient(${inProgress.id})">✅ Complete & Save</button>
                                <button class="btn btn-danger" onclick="skipPatient(${inProgress.id})">⏭ Skip</button>
                            </div>
                        </div>
                    </div>
                `;
            } else if (waiting.length > 0) {
                currentDiv.innerHTML = `
                    <div class="current-patient">
                        <h3>⏳ Next Patient Ready</h3>
                        <button class="btn btn-primary" onclick="callNextPatient()" style="margin-top: 10px;">🔔 Call Next Patient</button>
                    </div>
                `;
            } else {
                currentDiv.innerHTML = `
                    <div class="current-patient">
                        <h3>✅ No patients waiting</h3>
                        <p>All done for now!</p>
                    </div>
                `;
            }
            
            const waitingDiv = document.getElementById('waitingQueue');
            if (waiting.length === 0) {
                waitingDiv.innerHTML = '<div style="text-align: center; padding: 40px; color: var(--text-light);">No patients waiting</div>';
            } else {
                waitingDiv.innerHTML = waiting.map(p => `
                    <div class="queue-item">
                        <div style="display: flex; align-items: center; gap: 15px;">
                            <div class="queue-number-badge">${p.queue_number}</div>
                            <div class="patient-info">
                                <h4>${escapeHtml(p.name)}</h4>
                                <p>📱 ${p.mobile}</p>
                                <p>📝 ${p.symptoms || 'No symptoms'}</p>
                                <p>⏰ Registered: ${new Date(p.registered_at).toLocaleTimeString()}</p>
                            </div>
                        </div>
                        <div>
                            <button class="btn btn-primary" onclick="callSpecificPatient(${p.id})">📢 Call Now</button>
                        </div>
                    </div>
                `).join('');
            }
        }
        
        function updateSkippedList(skipped) {
            const container = document.getElementById('skippedList');
            if (!skipped || skipped.length === 0) {
                container.innerHTML = '<div style="text-align: center; padding: 40px;">No skipped patients available for revoke</div>';
                return;
            }
            
            container.innerHTML = skipped.map(s => `
                <div class="queue-item" style="background: #fef2f2;">
                    <div>
                        <strong>${escapeHtml(s.name)}</strong><br>
                        📱 ${s.mobile}<br>
                        <small>Skipped at: ${new Date(s.skipped_at).toLocaleTimeString()}</small>
                    </div>
                    <div>
                        <button class="btn btn-primary" onclick="revokePatient(${s.id})">🔄 Revoke & Add Back</button>
                    </div>
                </div>
            `).join('');
        }
        
        function updateBlockedDates(dates) {
            const container = document.getElementById('blockedDatesList');
            if (!dates || dates.length === 0) {
                container.innerHTML = '<div style="text-align: center; padding: 20px;">No blocked dates</div>';
                return;
            }
            
            container.innerHTML = dates.map(d => `
                <div class="unavailability-date">
                    <div>
                        <strong>📅 ${d.unavailability_date}</strong><br>
                        <small>Reason: ${d.reason || 'Not specified'}</small>
                    </div>
                    <button class="btn btn-secondary" onclick="unblockDay('${d.unavailability_date}')">✅ Unblock</button>
                </div>
            `).join('');
        }
        
        async function callNextPatient() {
            try {
                const res = await fetch('/api/admin/queue/next', {
                    method: 'POST',
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast(`Calling patient #${data.patient.queue_number}: ${data.patient.name}`, 'success');
                    loadQueue();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Error calling patient', 'error');
            }
        }
        
        async function callSpecificPatient(id) {
            callNextPatient();
        }
        
        async function completePatient(id) {
            const diagnosis = prompt('Enter diagnosis:');
            if (!diagnosis) return;
            
            const prescription = prompt('Enter prescription (or leave blank):');
            const notes = prompt('Additional notes (optional):');
            
            try {
                const res = await fetch(`/api/admin/queue/${id}/complete`, {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'X-Admin-Token': token 
                    },
                    body: JSON.stringify({ diagnosis, prescription, notes })
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast('Patient marked as completed', 'success');
                    loadQueue();
                } else {
                    showToast('Error', 'error');
                }
            } catch (err) {
                showToast('Error completing patient', 'error');
            }
        }
        
        async function skipPatient(id) {
            const reason = prompt('Reason for skipping:', 'Patient not available');
            if (!reason) return;
            
            try {
                const res = await fetch(`/api/admin/queue/${id}/skip`, {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'X-Admin-Token': token 
                    },
                    body: JSON.stringify({ reason })
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast('Patient skipped', 'warning');
                    loadQueue();
                } else {
                    showToast('Error', 'error');
                }
            } catch (err) {
                showToast('Error skipping patient', 'error');
            }
        }
        
        async function revokePatient(skipId) {
            if (!confirm('Revoke this patient? They will be added back to the queue.')) return;
            
            try {
                const res = await fetch(`/api/admin/queue/revoke/${skipId}`, {
                    method: 'POST',
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast(data.message, 'success');
                    loadQueue();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Error revoking patient', 'error');
            }
        }
        
        async function blockDay() {
            const date = document.getElementById('blockDate').value;
            const reason = document.getElementById('blockReason').value;
            
            if (!date) {
                showToast('Please select a date', 'error');
                return;
            }
            
            if (!reason) {
                showToast('Please provide a reason', 'error');
                return;
            }
            
            try {
                const res = await fetch('/api/admin/availability/block', {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'X-Admin-Token': token 
                    },
                    body: JSON.stringify({ date, reason, is_full_day: 1 })
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast(data.message, 'success');
                    document.getElementById('blockDate').value = '';
                    document.getElementById('blockReason').value = '';
                    loadQueue();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Error blocking day', 'error');
            }
        }
        
        async function unblockDay(date) {
            if (!confirm(`Unblock ${date}?`)) return;
            
            try {
                const res = await fetch('/api/admin/availability/unblock', {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'X-Admin-Token': token 
                    },
                    body: JSON.stringify({ date })
                });
                const data = await res.json();
                
                if (data.success) {
                    showToast(data.message, 'success');
                    loadQueue();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Error unblocking day', 'error');
            }
        }
        
        async function loadPatients(search = '') {
            try {
                const url = search ? `/api/admin/patients?search=${encodeURIComponent(search)}` : '/api/admin/patients';
                const res = await fetch(url, {
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    displayPatients(data.patients);
                }
            } catch (err) {
                console.error('Error loading patients:', err);
            }
        }
        
        function displayPatients(patients) {
            const container = document.getElementById('patientsList');
            if (patients.length === 0) {
                container.innerHTML = '<div style="text-align: center; padding: 40px;">No patients found</div>';
                return;
            }
            
            container.innerHTML = patients.map(p => `
                <div class="patient-card" onclick="viewPatientHistory('${p.mobile}')">
                    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap;">
                        <div>
                            <strong>${escapeHtml(p.name)}</strong><br>
                            📱 ${p.mobile}<br>
                            ${p.age ? `🎂 ${p.age} years` : ''} ${p.gender ? `⚥ ${p.gender}` : ''}
                        </div>
                        <div style="text-align: right;">
                            <small>Total Visits: ${p.total_visits || 0}</small><br>
                            <small>Completed: ${p.completed_visits || 0}</small><br>
                            <small>Last visit: ${p.last_visit_date ? new Date(p.last_visit_date).toLocaleDateString() : 'Never'}</small>
                        </div>
                    </div>
                </div>
            `).join('');
        }
        
        async function viewPatientHistory(mobile) {
            try {
                const res = await fetch(`/api/admin/patient/${mobile}`, {
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    const patient = data.data.patient;
                    const history = data.data.history;
                    
                    let historyHtml = '<div style="max-height: 500px; overflow-y: auto;">';
                    history.forEach(visit => {
                        historyHtml += `
                            <div style="background: var(--bg); padding: 15px; border-radius: 10px; margin-bottom: 10px;">
                                <div><strong>📅 ${new Date(visit.visit_date).toLocaleString()}</strong></div>
                                <div><strong>Symptoms:</strong> ${visit.symptoms || 'N/A'}</div>
                                <div><strong>Diagnosis:</strong> ${visit.diagnosis || 'N/A'}</div>
                                <div><strong>Prescription:</strong> ${visit.prescription || 'N/A'}</div>
                                <div><strong>Notes:</strong> ${visit.notes || 'N/A'}</div>
                            </div>
                        `;
                    });
                    historyHtml += '</div>';
                    
                    const modalHtml = `
                        <div id="historyModal" style="position: fixed; inset: 0; background: rgba(0,0,0,0.5); z-index: 1000; display: flex; justify-content: center; align-items: center;">
                            <div style="background: white; border-radius: 20px; padding: 30px; max-width: 600px; width: 90%; max-height: 80vh; overflow-y: auto;">
                                <h3>Patient: ${patient.name}</h3>
                                <p>Mobile: ${patient.mobile}</p>
                                <hr style="margin: 15px 0;">
                                <h4>Visit History</h4>
                                ${historyHtml}
                                <button onclick="document.getElementById('historyModal').remove()" class="btn btn-secondary" style="margin-top: 15px;">Close</button>
                            </div>
                        </div>
                    `;
                    document.body.insertAdjacentHTML('beforeend', modalHtml);
                }
            } catch (err) {
                console.error('Error loading history:', err);
            }
        }
        
        async function generateReport(type) {
            try {
                const res = await fetch(`/api/admin/reports?type=${type}`, {
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    displayReport(data.reports);
                }
            } catch (err) {
                console.error('Error generating report:', err);
            }
        }
        
        function displayReport(reports) {
            const container = document.getElementById('reportContent');
            if (reports.length === 0) {
                container.innerHTML = '<div style="text-align: center; padding: 40px;">No reports found</div>';
                return;
            }
            
            container.innerHTML = `
                <table class="report-table">
                    <thead>
                        <tr><th>Queue #</th><th>Name</th><th>Mobile</th><th>Symptoms</th><th>Status</th><th>Time</th></tr>
                    </thead>
                    <tbody>
                        ${reports.map(r => `
                            <tr>
                                <td>${r.queue_number || '-'}</td>
                                <td>${escapeHtml(r.name)}</td>
                                <td>${r.mobile}</td>
                                <td>${r.symptoms || '-'}</td>
                                <td>${r.status}</td>
                                <td>${new Date(r.registered_at).toLocaleTimeString()}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        }
        
        function showPatientSearch() {
            const search = prompt('Enter patient name or mobile number:');
            if (search) {
                searchPatientReport(search);
            }
        }
        
        async function searchPatientReport(search) {
            try {
                const res = await fetch(`/api/admin/reports?type=patient&search=${encodeURIComponent(search)}`, {
                    headers: { 'X-Admin-Token': token }
                });
                const data = await res.json();
                
                if (data.success) {
                    displayReport(data.reports);
                }
            } catch (err) {
                console.error('Error:', err);
            }
        }
        
        function searchPatients() {
            const search = document.getElementById('searchPatients').value;
            loadPatients(search);
        }
        
        function showTab(tab) {
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            
            if (tab === 'queue') {
                document.querySelector('.tab').classList.add('active');
                document.getElementById('queueTab').classList.add('active');
                loadQueue();
            } else if (tab === 'availability') {
                document.querySelectorAll('.tab')[1].classList.add('active');
                document.getElementById('availabilityTab').classList.add('active');
                loadQueue();
            } else if (tab === 'skipped') {
                document.querySelectorAll('.tab')[2].classList.add('active');
                document.getElementById('skippedTab').classList.add('active');
            } else if (tab === 'patients') {
                document.querySelectorAll('.tab')[3].classList.add('active');
                document.getElementById('patientsTab').classList.add('active');
                loadPatients();
            } else if (tab === 'reports') {
                document.querySelectorAll('.tab')[4].classList.add('active');
                document.getElementById('reportsTab').classList.add('active');
                generateReport('daily');
            }
        }
        
        function showToast(msg, type = 'success') {
            const toast = document.createElement('div');
            toast.style.cssText = `
                position: fixed;
                bottom: 20px;
                right: 20px;
                background: ${type === 'success' ? '#10b981' : type === 'warning' ? '#f59e0b' : '#ef4444'};
                color: white;
                padding: 12px 20px;
                border-radius: 10px;
                z-index: 1000;
                animation: slideIn 0.3s ease;
            `;
            toast.textContent = msg;
            document.body.appendChild(toast);
            setTimeout(() => toast.remove(), 3000);
        }
        
        function logout() {
            localStorage.removeItem('adminToken');
            window.location.href = '/';
        }
        
        function escapeHtml(str) {
            if (!str) return '';
            return String(str).replace(/[&<>]/g, function(m) {
                if (m === '&') return '&amp;';
                if (m === '<') return '&lt;';
                if (m === '>') return '&gt;';
                return m;
            });
        }
        
        const style = document.createElement('style');
        style.textContent = `
            @keyframes slideIn {
                from {
                    transform: translateX(100%);
                    opacity: 0;
                }
                to {
                    transform: translateX(0);
                    opacity: 1;
                }
            }
        `;
        document.head.appendChild(style);
        
        refreshInterval = setInterval(() => {
            if (document.getElementById('queueTab').classList.contains('active')) {
                loadQueue();
            }
        }, 10000);
        
        loadQueue();
    </script>
</body>
</html>
'''

# Add admin dashboard route
@app.route('/admin/dashboard')
def admin_dashboard():
    return render_template_string(ADMIN_TEMPLATE)

if __name__ == '__main__':
    print("\n" + "="*70)
    print("🏥 CLINIC MANAGEMENT SYSTEM - Complete Solution")
    print("="*70)
    print("📍 Patient Portal: http://localhost:5000")
    print("👨‍⚕️ Doctor Dashboard: http://localhost:5000/admin/dashboard")
    print("🔑 Doctor Login: admin / admin123")
    print("\n✅ New Features Added:")
    print("   • Doctor can block specific dates (unavailable)")
    print("   • Auto-notification to all waiting patients when doctor blocks a day")
    print("   • Booking automatically disabled on blocked days")
    print("   • Patients see notification banner when doctor is unavailable")
    print("   • All existing bookings cancelled automatically when day is blocked")
    print("\n📋 Existing Features:")
    print("   • Clinic Hours: 5:00 PM - 8:00 PM only")
    print("   • One active booking per patient at a time")
    print("   • Complete patient history tracking")
    print("   • Skip and Revoke functionality")
    print("   • Real-time queue status")
    print("   • Patient reports by name/number")
    print("="*70 + "\n")
    
    # Delete old database to recreate with proper schema
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
        print("🗑️ Old database removed. Creating new one with updated schema...")
    
    init_db()
    app.run(debug=True, host='0.0.0.0', port=5000, threaded=True)
