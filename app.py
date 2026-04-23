from flask import Flask, render_template_string, request, jsonify, redirect, url_for
from flask_cors import CORS
import sqlite3
import os
from datetime import datetime
from functools import wraps
import hashlib
import re

app = Flask(__name__)
CORS(app)

# ==================== DATABASE SETUP ====================
DB_PATH = os.path.join(os.path.dirname(__file__), 'clinic_appointments.db')

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn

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
    
    # Appointments/Queue table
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
            doctor_notes TEXT,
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
            FOREIGN KEY (mobile) REFERENCES patients (mobile)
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
    
    # Create indexes
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_queue_status ON queue(status)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_queue_priority ON queue(priority DESC, registered_at)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_patient_mobile ON patients(mobile)')
    
    conn.commit()
    conn.close()
    print("✅ Database initialized with queue system")

init_db()

# ==================== HELPER FUNCTIONS ====================
def generate_queue_number():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT MAX(queue_number) FROM queue WHERE date(registered_at) = date("now")')
    max_num = cursor.fetchone()[0]
    conn.close()
    return (max_num or 0) + 1

def get_current_queue():
    """Get today's queue in order"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT q.*, p.age, p.gender 
        FROM queue q
        LEFT JOIN patients p ON q.mobile = p.mobile
        WHERE date(q.registered_at) = date("now")
        ORDER BY q.priority DESC, q.queue_number ASC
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
            SUM(CASE WHEN status = 'waiting' THEN 1 ELSE 0 END) as waiting,
            SUM(CASE WHEN status = 'in-progress' THEN 1 ELSE 0 END) as in_progress,
            SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) as completed,
            SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) as skipped
        FROM queue
        WHERE date(registered_at) = date("now")
    ''')
    stats = dict(cursor.fetchone())
    conn.close()
    return stats

def get_patient_history(mobile):
    """Get complete patient history"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get patient info
    cursor.execute('SELECT * FROM patients WHERE mobile = ?', (mobile,))
    patient = cursor.fetchone()
    
    # Get visit history
    cursor.execute('''
        SELECT * FROM medical_history 
        WHERE mobile = ? 
        ORDER BY visit_date DESC
    ''', (mobile,))
    history = [dict(row) for row in cursor.fetchall()]
    
    # Get current queue status
    cursor.execute('''
        SELECT * FROM queue 
        WHERE mobile = ? AND date(registered_at) = date("now")
        ORDER BY registered_at DESC LIMIT 1
    ''', (mobile,))
    current_queue = cursor.fetchone()
    
    conn.close()
    
    return {
        'patient': dict(patient) if patient else None,
        'history': history,
        'current_queue': dict(current_queue) if current_queue else None
    }

# ==================== AUTH DECORATOR ====================
def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('X-Admin-Token')
        if not token:
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        
        # Simple token validation (can be enhanced)
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM admin WHERE id = 1 AND ? = ?', (token, 'valid'))
        # For demo, we'll use a simpler approach
        conn.close()
        
        if token != 'admin_secret_token_2024':
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

# ==================== API ROUTES ====================

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route('/patient/<mobile>')
def patient_dashboard(mobile):
    """Patient view their history"""
    data = get_patient_history(mobile)
    return render_template_string(PATIENT_TEMPLATE, patient=data['patient'], history=data['history'], current=data['current_queue'])

# Patient Registration & Booking
@app.route('/api/register', methods=['POST'])
def register_patient():
    data = request.json
    
    mobile = re.sub(r'\D', '', data.get('mobile', ''))
    if len(mobile) < 10 or len(mobile) > 15:
        return jsonify({'success': False, 'error': 'Invalid mobile number'}), 400
    
    name = data.get('name', '').strip()
    if not name:
        return jsonify({'success': False, 'error': 'Name required'}), 400
    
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
        INSERT INTO queue (mobile, name, symptoms, priority, queue_number)
        VALUES (?, ?, ?, ?, ?)
    ''', (mobile, name, data.get('symptoms', ''), data.get('priority', 0), queue_num))
    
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
        'message': f"Registration successful! Your queue number is {queue_num}. Estimated wait: {wait_time} minutes."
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
                AND queue_number < q.queue_number) as ahead_count
        FROM queue q
        WHERE q.mobile = ? AND date(q.registered_at) = date("now")
        ORDER BY q.registered_at DESC LIMIT 1
    ''', (mobile,))
    
    queue_entry = cursor.fetchone()
    conn.close()
    
    if not queue_entry:
        return jsonify({'success': False, 'error': 'No active queue entry found'}), 404
    
    entry = dict(queue_entry)
    entry['ahead_count'] = entry.get('ahead_count', 0)
    entry['estimated_wait'] = entry['ahead_count'] * 15
    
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
        # Return a token (simplified for demo)
        token = 'admin_secret_token_2024'
        return jsonify({'success': True, 'token': token, 'clinic_name': admin['clinic_name']})
    
    return jsonify({'success': False, 'error': 'Invalid credentials'}), 401

@app.route('/api/admin/queue', methods=['GET'])
@admin_required
def get_queue():
    queue = get_current_queue()
    stats = get_queue_stats()
    
    return jsonify({
        'success': True,
        'queue': queue,
        'stats': stats
    })

@app.route('/api/admin/queue/next', methods=['POST'])
@admin_required
def next_patient():
    """Start next waiting patient"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get next waiting patient
    cursor.execute('''
        SELECT * FROM queue
        WHERE date(registered_at) = date("now") AND status = 'waiting'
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
        INSERT INTO medical_history (mobile, symptoms, diagnosis, prescription, notes)
        VALUES (?, ?, ?, ?, ?)
    ''', (queue_entry['mobile'], queue_entry['symptoms'], diagnosis, prescription, notes))
    
    # Update patient last visit
    cursor.execute('''
        UPDATE patients SET last_visit = CURRENT_TIMESTAMP
        WHERE mobile = ?
    ''', (queue_entry['mobile'],))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'message': 'Patient marked as completed'})

@app.route('/api/admin/queue/<int:queue_id>/skip', methods=['POST'])
@admin_required
def skip_patient(queue_id):
    data = request.json
    reason = data.get('reason', '')
    
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        UPDATE queue 
        SET status = 'skipped', doctor_notes = ?
        WHERE id = ?
    ''', (f"Skipped: {reason}", queue_id))
    
    conn.commit()
    conn.close()
    
    return jsonify({'success': True, 'message': 'Patient skipped'})

@app.route('/api/admin/patients', methods=['GET'])
@admin_required
def get_patients():
    search = request.args.get('search', '')
    conn = get_db()
    cursor = conn.cursor()
    
    if search:
        cursor.execute('''
            SELECT p.*, 
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile) as visit_count,
                   (SELECT MAX(registered_at) FROM queue WHERE mobile = p.mobile) as last_visit
            FROM patients p
            WHERE p.mobile LIKE ? OR p.name LIKE ?
            ORDER BY p.last_visit DESC
        ''', (f'%{search}%', f'%{search}%'))
    else:
        cursor.execute('''
            SELECT p.*, 
                   (SELECT COUNT(*) FROM queue WHERE mobile = p.mobile) as visit_count,
                   (SELECT MAX(registered_at) FROM queue WHERE mobile = p.mobile) as last_visit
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

HTML_TEMPLATE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Clinic Appointment System - Direct Booking</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        
        :root {
            --primary: #0891b2;
            --primary-dark: #0e7490;
            --secondary: #14b8a6;
            --danger: #ef4444;
            --warning: #f59e0b;
            --success: #10b981;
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
        
        /* Header */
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
        
        /* Main Grid */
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
        
        /* Registration Card */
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
        
        .form-group textarea {
            resize: vertical;
            min-height: 80px;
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
        
        /* Queue Info */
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
        
        /* Status Card */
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
        
        /* Toast */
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
        
        /* Modal */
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
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <div class="logo">
                <h1>🏥 Dr Sunil Jain Clinic</h1>
                <p>Simple & Fast Appointment System</p>
            </div>
            <button class="admin-btn" onclick="openAdminLogin()">👨‍⚕️ Doctor Login</button>
        </div>
        
        <div class="main-grid">
            <!-- Left: Registration Form -->
            <div class="card">
                <h2 class="card-title">📝 New Patient Registration</h2>
                <form id="registerForm">
                    <div class="form-group">
                        <label>📱 Mobile Number *</label>
                        <input type="tel" id="mobile" placeholder="Enter 10-digit mobile number" required>
                    </div>
                    <div class="form-group">
                        <label>👤 Full Name *</label>
                        <input type="text" id="name" placeholder="Enter full name" required>
                    </div>
                    <div class="form-group">
                        <label>🎂 Age</label>
                        <input type="number" id="age" placeholder="Optional">
                    </div>
                    <div class="form-group">
                        <label>⚥ Gender</label>
                        <select id="gender">
                            <option value="">Select</option>
                            <option value="Male">Male</option>
                            <option value="Female">Female</option>
                            <option value="Other">Other</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>📝 Symptoms / Reason for visit *</label>
                        <textarea id="symptoms" placeholder="Describe your symptoms or reason for visit" required></textarea>
                    </div>
                    <button type="submit" class="btn-submit">Get Queue Number →</button>
                </form>
            </div>
            
            <!-- Right: Queue Status -->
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
    
    <!-- Admin Login Modal -->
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
        
        // Register patient
        document.getElementById('registerForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            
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
                    
                    // Clear form
                    document.getElementById('mobile').value = '';
                    document.getElementById('name').value = '';
                    document.getElementById('age').value = '';
                    document.getElementById('gender').value = '';
                    document.getElementById('symptoms').value = '';
                    
                    // Start refreshing queue status
                    startRefresh();
                } else {
                    showToast(data.error, 'error');
                }
            } catch (err) {
                showToast('Network error', 'error');
            }
            
            showLoading(false);
        });
        
        // Check queue status by mobile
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
                    
                    resultDiv.innerHTML = `
                        <div style="margin-top: 15px; padding: 15px; background: #f0fdf4; border-radius: 12px;">
                            <div><strong>Queue Number:</strong> #${data.data.queue_number}</div>
                            <div><strong>Status:</strong> <span class="status-badge ${statusClass}">${data.data.status}</span></div>
                            <div><strong>Patients ahead:</strong> ${data.data.ahead_count}</div>
                            <div><strong>Est. wait:</strong> ${data.data.estimated_wait} minutes</div>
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
        
        // Get live stats
        async function loadLiveStats() {
            try {
                // This would need an admin token, but for demo we'll show placeholder
                // In production, you'd have a public endpoint for stats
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
                // Silent fail for public view
            }
        }
        
        function startRefresh() {
            if (refreshInterval) clearInterval(refreshInterval);
            refreshInterval = setInterval(loadLiveStats, 10000);
            loadLiveStats();
        }
        
        // Admin functions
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
        
        // Initialize
        startRefresh();
        
        // Enter key support
        document.getElementById('checkMobile').addEventListener('keypress', (e) => {
            if (e.key === 'Enter') checkStatus();
        });
    </script>
</body>
</html>
'''

# Add Admin Dashboard Template here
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
            font-family: 'Segoe UI', system-ui, sans-serif;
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
        
        .stat-label {
            color: var(--text-light);
            margin-top: 5px;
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
        
        .patient-info h4 {
            margin-bottom: 5px;
        }
        
        .patient-info p {
            color: var(--text-light);
            font-size: 0.85rem;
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
        
        .btn-primary {
            background: var(--success);
            color: white;
        }
        
        .btn-warning {
            background: var(--warning);
            color: white;
        }
        
        .btn-danger {
            background: var(--danger);
            color: white;
        }
        
        .btn-secondary {
            background: #cbd5e1;
            color: var(--text);
        }
        
        .treatment-form {
            margin-top: 15px;
            display: none;
        }
        
        .treatment-form.show {
            display: block;
        }
        
        textarea {
            width: 100%;
            padding: 10px;
            border: 2px solid var(--border);
            border-radius: 8px;
            margin: 10px 0;
            resize: vertical;
            font-family: inherit;
        }
        
        .search-box {
            width: 100%;
            padding: 12px;
            border: 2px solid var(--border);
            border-radius: 10px;
            margin-bottom: 20px;
        }
        
        .nav-tabs {
            display: flex;
            gap: 10px;
            margin-bottom: 20px;
            border-bottom: 2px solid var(--border);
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
    </style>
</head>
<body>
    <div class="admin-container">
        <div class="admin-header">
            <div>
                <h1>👨‍⚕️ Doctor Dashboard</h1>
                <p id="clinicName" style="color: var(--text-light);">Clinic Management System</p>
            </div>
            <div>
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
        </div>
        
        <div class="nav-tabs">
            <button class="tab active" onclick="showTab('queue')">📋 Active Queue</button>
            <button class="tab" onclick="showTab('patients')">👥 Patient Records</button>
        </div>
        
        <!-- Queue Tab -->
        <div id="queueTab" class="tab-content active">
            <div class="queue-section">
                <div id="currentPatientDiv"></div>
                
                <h3 style="margin-bottom: 20px;">📋 Waiting List</h3>
                <div id="waitingQueue" class="queue-list"></div>
            </div>
        </div>
        
        <!-- Patients Tab -->
        <div id="patientsTab" class="tab-content">
            <div class="queue-section">
                <input type="text" class="search-box" id="searchPatients" placeholder="🔍 Search by name or mobile number..." onkeyup="searchPatients()">
                <div id="patientsList"></div>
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
        }
        
        function updateQueue(queue) {
            const inProgress = queue.find(p => p.status === 'in-progress');
            const waiting = queue.filter(p => p.status === 'waiting');
            
            // Current patient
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
            
            // Waiting queue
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
            // For simplicity, just start this patient
            try {
                const res = await fetch(`/api/admin/queue/next`, {
                    method: 'POST',
                    headers: { 'X-Admin-Token': token }
                });
                // This would need a specific endpoint, but for demo we'll reload
                loadQueue();
            } catch (err) {
                console.error(err);
            }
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
            const reason = prompt('Reason for skipping:');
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
                            <small>Visits: ${p.visit_count || 0}</small><br>
                            <small>Last visit: ${p.last_visit ? new Date(p.last_visit).toLocaleDateString() : 'Never'}</small>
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
                    const current = data.data.current_queue;
                    
                    let historyHtml = '<div style="max-height: 500px; overflow-y: auto;">';
                    history.forEach(visit => {
                        historyHtml += `
                            <div style="background: var(--bg); padding: 15px; border-radius: 10px; margin-bottom: 10px;">
                                <div><strong>📅 ${new Date(visit.visit_date).toLocaleDateString()}</strong></div>
                                <div><strong>Symptoms:</strong> ${visit.symptoms || 'N/A'}</div>
                                <div><strong>Diagnosis:</strong> ${visit.diagnosis || 'N/A'}</div>
                                <div><strong>Prescription:</strong> ${visit.prescription || 'N/A'}</div>
                                <div><strong>Notes:</strong> ${visit.notes || 'N/A'}</div>
                            </div>
                        `;
                    });
                    historyHtml += '</div>';
                    
                    alert(`Patient: ${patient.name}\nMobile: ${patient.mobile}\n\nVisit History:\n${history.map(h => `${h.visit_date}: ${h.diagnosis}`).join('\\n')}`);
                    
                    // You can implement a modal here for better display
                }
            } catch (err) {
                console.error('Error loading history:', err);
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
            } else {
                document.querySelectorAll('.tab')[1].classList.add('active');
                document.getElementById('patientsTab').classList.add('active');
                loadPatients();
            }
        }
        
        function showToast(msg, type = 'success') {
            const toast = document.createElement('div');
            toast.style.cssText = `
                position: fixed;
                bottom: 20px;
                right: 20px;
                background: ${type === 'success' ? '#10b981' : '#ef4444'};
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
        
        // Start auto-refresh
        refreshInterval = setInterval(() => {
            if (document.getElementById('queueTab').classList.contains('active')) {
                loadQueue();
            }
        }, 10000);
        
        // Initial load
        loadQueue();
        
        // Add animation style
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
    </script>
</body>
</html>
'''

# Add admin dashboard route
@app.route('/admin/dashboard')
def admin_dashboard():
    return render_template_string(ADMIN_TEMPLATE)

if __name__ == '__main__':
    print("\n" + "="*60)
    print("🏥 CLINIC MANAGEMENT SYSTEM - Direct Booking")
    print("="*60)
    print("📍 Patient Portal: http://localhost:5000")
    print("👨‍⚕️ Doctor Dashboard: http://localhost:5000/admin/dashboard")
    print("🔑 Doctor Login: admin / admin123")
    print("\n✅ Features:")
    print("   • No time slots - simple queue system")
    print("   • Mobile number as primary key")
    print("   • Complete patient history tracking")
    print("   • Doctor can mark as completed/skipped")
    print("   • Real-time queue status")
    print("="*60 + "\n")
    app.run(debug=True, host='0.0.0.0', port=5000, threaded=True)
