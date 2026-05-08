import os
import io
import base64
import sqlite3
import secrets
from datetime import datetime, timezone, timedelta
from functools import wraps

from flask import Flask, request, jsonify, send_from_directory
import qrcode

# ============== Config ==============
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('DB_DIR', os.path.join(BASE_DIR, 'data'))
DB_PATH = os.path.join(DATA_DIR, 'learning.db')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'admin888')
PORT = int(os.environ.get('PORT', 3000))

os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder='public', static_url_path='')

# ============== Database ==============
BJ_TZ = timezone(timedelta(hours=8))


def now_bj():
    return datetime.now(BJ_TZ).strftime('%Y-%m-%d %H:%M:%S')


def get_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA foreign_keys=ON')
    return db


def init_db():
    db = get_db()
    db.executescript('''
        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            video_url TEXT DEFAULT '',
            video_name TEXT DEFAULT '',
            code TEXT UNIQUE NOT NULL,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT NOT NULL,
            correct_answer TEXT NOT NULL,
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS enrollments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            student_name TEXT NOT NULL,
            phone TEXT DEFAULT '',
            signed_in INTEGER DEFAULT 0,
            signed_in_at TEXT,
            video_watched INTEGER DEFAULT 0,
            video_watched_at TEXT,
            exam_score INTEGER,
            exam_total INTEGER,
            exam_passed INTEGER DEFAULT 0,
            exam_completed_at TEXT,
            completed INTEGER DEFAULT 0,
            completed_at TEXT,
            created_at TEXT,
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
        );
    ''')
    db.commit()
    db.close()


def row_to_dict(row):
    if row is None:
        return None
    return dict(row)


def rows_to_list(rows):
    return [dict(r) for r in rows]


def generate_code():
    return secrets.token_hex(3).upper()[:6]


def check_completion(db, enrollment_id):
    e = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (enrollment_id,)).fetchone())
    if e and e['signed_in'] and e['video_watched'] and e['exam_passed'] and not e['completed']:
        db.execute('UPDATE enrollments SET completed=1, completed_at=? WHERE id=?', (now_bj(), enrollment_id))
        db.commit()


# ============== Static Files ==============
@app.route('/')
def index():
    return send_from_directory('public', 'index.html')


# ============== API: Admin Auth ==============
@app.route('/api/admin/login', methods=['POST'])
def admin_login():
    data = request.get_json(force=True)
    if data.get('password') == ADMIN_PASSWORD:
        return jsonify(success=True)
    return jsonify(success=False, message='管理员密码错误')


# ============== API: Courses ==============
@app.route('/api/courses', methods=['POST'])
def create_course():
    data = request.get_json(force=True)
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify(message='课程标题不能为空'), 400

    description = data.get('description', '')
    video_url = data.get('video_url', '')
    video_name = data.get('video_name', '')
    questions = data.get('questions', [])
    code = generate_code()

    db = get_db()
    try:
        cur = db.execute(
            'INSERT INTO courses (title, description, video_url, video_name, code, created_at) VALUES (?,?,?,?,?,?)',
            (title, description, video_url, video_name, code, now_bj())
        )
        course_id = cur.lastrowid

        for q in questions:
            db.execute(
                'INSERT INTO questions (course_id, content, option_a, option_b, option_c, option_d, correct_answer) VALUES (?,?,?,?,?,?,?)',
                (course_id, q['content'], q['option_a'], q['option_b'], q['option_c'], q['option_d'], q['correct_answer'])
            )
        db.commit()
        return jsonify(success=True, course={'id': course_id, 'code': code, 'title': title})
    except Exception as ex:
        return jsonify(message=f'创建课程失败: {ex}'), 500
    finally:
        db.close()


@app.route('/api/courses', methods=['GET'])
def list_courses():
    db = get_db()
    courses = rows_to_list(db.execute('''
        SELECT c.*,
            (SELECT COUNT(*) FROM questions WHERE course_id=c.id) AS question_count,
            (SELECT COUNT(*) FROM enrollments WHERE course_id=c.id) AS student_count,
            (SELECT COUNT(*) FROM enrollments WHERE course_id=c.id AND completed=1) AS completed_count
        FROM courses c ORDER BY c.created_at DESC
    ''').fetchall())
    db.close()
    return jsonify(courses)


@app.route('/api/courses/<int:cid>', methods=['GET'])
def get_course(cid):
    db = get_db()
    course = row_to_dict(db.execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone())
    if not course:
        db.close()
        return jsonify(message='课程不存在'), 404
    course['questions'] = rows_to_list(db.execute('SELECT * FROM questions WHERE course_id=?', (cid,)).fetchall())
    db.close()
    return jsonify(course)


@app.route('/api/courses/code/<code>', methods=['GET'])
def get_course_by_code(code):
    db = get_db()
    course = row_to_dict(db.execute('SELECT * FROM courses WHERE code=?', (code,)).fetchone())
    if not course:
        db.close()
        return jsonify(message='课程不存在，请检查课程编号'), 404
    course['questions'] = rows_to_list(db.execute(
        'SELECT id, content, option_a, option_b, option_c, option_d FROM questions WHERE course_id=?',
        (course['id'],)
    ).fetchall())
    db.close()
    return jsonify(course)


@app.route('/api/courses/<int:cid>', methods=['DELETE'])
def delete_course(cid):
    db = get_db()
    db.execute('DELETE FROM enrollments WHERE course_id=?', (cid,))
    db.execute('DELETE FROM questions WHERE course_id=?', (cid,))
    db.execute('DELETE FROM courses WHERE id=?', (cid,))
    db.commit()
    db.close()
    return jsonify(success=True)


# ============== API: QR Code ==============
@app.route('/api/courses/<int:cid>/qrcode', methods=['GET'])
def course_qrcode(cid):
    db = get_db()
    course = row_to_dict(db.execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone())
    db.close()
    if not course:
        return jsonify(message='课程不存在'), 404

    base_url = os.environ.get('BASE_URL', request.host_url.rstrip('/'))
    url = f'{base_url}?course={course["code"]}'

    qr = qrcode.QRCode(version=1, box_size=10, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color='#5B5EA6', back_color='white')

    buf = io.BytesIO()
    img.save(buf, format='PNG')
    b64 = base64.b64encode(buf.getvalue()).decode('utf-8')
    data_url = f'data:image/png;base64,{b64}'

    return jsonify(qrcode=data_url, url=url, code=course['code'])


# ============== API: Enrollment & Learning ==============
@app.route('/api/enroll', methods=['POST'])
def enroll():
    data = request.get_json(force=True)
    course_code = (data.get('course_code') or '').strip().upper()
    student_name = (data.get('student_name') or '').strip()
    phone = data.get('phone', '')

    if not course_code or not student_name:
        return jsonify(message='课程编号和姓名不能为空'), 400

    db = get_db()
    course = row_to_dict(db.execute('SELECT * FROM courses WHERE code=?', (course_code,)).fetchone())
    if not course:
        db.close()
        return jsonify(message='课程不存在，请检查课程编号'), 404

    enrollment = row_to_dict(db.execute(
        'SELECT * FROM enrollments WHERE course_id=? AND student_name=?',
        (course['id'], student_name)
    ).fetchone())

    if not enrollment:
        cur = db.execute(
            'INSERT INTO enrollments (course_id, student_name, phone, signed_in, signed_in_at, created_at) VALUES (?,?,?,1,?,?)',
            (course['id'], student_name, phone, now_bj(), now_bj())
        )
        db.commit()
        enrollment = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (cur.lastrowid,)).fetchone())

    questions = rows_to_list(db.execute(
        'SELECT id, content, option_a, option_b, option_c, option_d FROM questions WHERE course_id=?',
        (course['id'],)
    ).fetchall())
    course['questions'] = questions
    db.close()

    return jsonify(success=True, enrollment=enrollment, course=course)


@app.route('/api/enrollments/<int:eid>/video-watched', methods=['POST'])
def mark_video_watched(eid):
    db = get_db()
    enrollment = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (eid,)).fetchone())
    if not enrollment:
        db.close()
        return jsonify(message='记录不存在'), 404

    if not enrollment['video_watched']:
        db.execute('UPDATE enrollments SET video_watched=1, video_watched_at=? WHERE id=?', (now_bj(), eid))
        db.commit()

    check_completion(db, eid)
    updated = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (eid,)).fetchone())
    db.close()
    return jsonify(success=True, enrollment=updated)


@app.route('/api/enrollments/<int:eid>/submit-exam', methods=['POST'])
def submit_exam(eid):
    data = request.get_json(force=True)
    answers = data.get('answers', {})

    db = get_db()
    enrollment = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (eid,)).fetchone())
    if not enrollment:
        db.close()
        return jsonify(message='记录不存在'), 404

    questions = rows_to_list(db.execute('SELECT * FROM questions WHERE course_id=?', (enrollment['course_id'],)).fetchall())

    score = 0
    details = []
    for q in questions:
        user_answer = answers.get(str(q['id']))
        is_correct = user_answer == q['correct_answer']
        if is_correct:
            score += 1
        details.append({
            'question': q['content'],
            'userAnswer': user_answer,
            'correctAnswer': q['correct_answer'],
            'isCorrect': is_correct
        })

    total = len(questions)
    import math
    passed = 1 if total > 0 and score >= math.ceil(total * 0.6) else 0

    db.execute(
        'UPDATE enrollments SET exam_score=?, exam_total=?, exam_passed=?, exam_completed_at=? WHERE id=?',
        (score, total, passed, now_bj(), eid)
    )
    db.commit()

    check_completion(db, eid)
    updated = row_to_dict(db.execute('SELECT * FROM enrollments WHERE id=?', (eid,)).fetchone())
    db.close()

    return jsonify(success=True, score=score, total=total, passed=bool(passed), details=details, enrollment=updated)


# ============== API: Student Records ==============
@app.route('/api/students/records', methods=['GET'])
def student_records():
    name = request.args.get('name', '').strip()
    phone = request.args.get('phone', '').strip()

    db = get_db()
    records = []
    if name:
        records = rows_to_list(db.execute('''
            SELECT e.*, c.title AS course_title, c.code AS course_code
            FROM enrollments e JOIN courses c ON e.course_id=c.id
            WHERE e.student_name=? ORDER BY e.created_at DESC
        ''', (name,)).fetchall())
    elif phone:
        records = rows_to_list(db.execute('''
            SELECT e.*, c.title AS course_title, c.code AS course_code
            FROM enrollments e JOIN courses c ON e.course_id=c.id
            WHERE e.phone=? ORDER BY e.created_at DESC
        ''', (phone,)).fetchall())
    db.close()

    stats = {
        'total': len(records),
        'completed': sum(1 for r in records if r['completed']),
        'inProgress': sum(1 for r in records if not r['completed'])
    }
    return jsonify(records=records, stats=stats)


# ============== API: Course Progress (Admin) ==============
@app.route('/api/courses/<int:cid>/progress', methods=['GET'])
def course_progress(cid):
    db = get_db()
    course = row_to_dict(db.execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone())
    if not course:
        db.close()
        return jsonify(message='课程不存在'), 404

    enrollments = rows_to_list(db.execute(
        'SELECT * FROM enrollments WHERE course_id=? ORDER BY created_at DESC', (cid,)
    ).fetchall())
    db.close()

    summary = {
        'total': len(enrollments),
        'signedIn': sum(1 for e in enrollments if e['signed_in']),
        'videoWatched': sum(1 for e in enrollments if e['video_watched']),
        'examCompleted': sum(1 for e in enrollments if e['exam_score'] is not None),
        'examPassed': sum(1 for e in enrollments if e['exam_passed']),
        'allCompleted': sum(1 for e in enrollments if e['completed'])
    }
    return jsonify(course=course, enrollments=enrollments, summary=summary)


# ============== API: Seed Demo Data ==============
@app.route('/api/seed', methods=['POST'])
def seed_data():
    db = get_db()
    count = db.execute('SELECT COUNT(*) AS cnt FROM courses').fetchone()['cnt']
    if count > 0:
        db.close()
        return jsonify(success=True, message='已有课程数据，跳过初始化')

    code = generate_code()
    cur = db.execute(
        'INSERT INTO courses (title, description, video_url, video_name, code, created_at) VALUES (?,?,?,?,?,?)',
        (
            '安全生产基础知识培训',
            '本课程涵盖安全生产法律法规、安全操作规程、应急处理等基础知识，适用于全体员工安全教育培训。',
            'https://media.w3.org/2010/05/sintel/trailer.mp4',
            '安全生产培训视频.mp4',
            code,
            now_bj()
        )
    )
    course_id = cur.lastrowid

    seed_questions = [
        ('我国安全生产工作的方针是什么？', '安全第一、预防为主、综合治理', '预防为主、防消结合', '安全第一、人人有责', '预防为主、安全第一', 'A'),
        ('发生火灾时，正确的逃生方法是？', '乘坐电梯快速下楼', '用湿毛巾捂住口鼻，弯腰低姿沿安全通道撤离', '从高楼窗户跳下逃生', '躲在床底下等待救援', 'B'),
        ('灭火器的使用步骤口诀是？', '提、拔、握、压', '拔、提、压、握', '握、压、提、拔', '压、握、拔、提', 'A'),
        ('以下哪种行为违反安全生产规定？', '佩戴安全帽进入施工现场', '未经安全培训直接上岗操作', '按照操作规程使用机械设备', '定期检查维护安全防护设施', 'B'),
        ('发现有人触电时，急救的第一步应该是？', '立即拨打120急救电话', '对触电者进行心肺复苏', '立即切断电源或用绝缘物使触电者脱离电源', '直接用手将触电者拉离电源', 'C'),
    ]
    for q in seed_questions:
        db.execute(
            'INSERT INTO questions (course_id, content, option_a, option_b, option_c, option_d, correct_answer) VALUES (?,?,?,?,?,?,?)',
            (course_id, *q)
        )
    db.commit()
    db.close()
    return jsonify(success=True, message='示例课程创建成功', courseCode=code)


# ============== Catch-all ==============
@app.route('/<path:path>')
def catch_all(path):
    # Try static file first
    try:
        return send_from_directory('public', path)
    except Exception:
        return send_from_directory('public', 'index.html')


# ============== Main ==============
if __name__ == '__main__':
    init_db()
    print('=' * 44)
    print('  在线学习打卡系统已启动')
    print(f'  访问地址: http://localhost:{PORT}')
    print(f'  管理员密码: {ADMIN_PASSWORD}')
    print('=' * 44)
    app.run(host='0.0.0.0', port=PORT, debug=False)
