"""SQLite run history. Each operation owns a connection and transaction."""
from contextlib import contextmanager
import json
import sqlite3
from uuid import uuid4
from agent.followup import snapshot


class AlreadyClarified(Exception):
    pass


class SourceUnavailable(Exception):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail
        super().__init__(detail)


def source_snapshot(row):
    if row['status'] != 'answered' or not row.get('finished_at'):
        raise SourceUnavailable(409, '来源运行尚未完成有效回答')
    result = row.get('result') or json.loads(row.get('result_json') or 'null') or {}
    state = result.get('state', {})
    answer = state.get('answer') or {}
    if answer.get('confidence') == 'low':
        raise SourceUnavailable(409, '来源回答置信度较低，不能用于追问')
    if not answer:
        raise SourceUnavailable(409, '来源回答不可用')
    value = (snapshot(row['id'], row['question'], state, profile=row['dataset']) if row.get('dataset', 'v1') != 'v1'
             else snapshot(row['id'], row['question'], state))
    if value['time'] is None and value['metric'] is None:
        raise SourceUnavailable(409, '上一条分析没有可沿用的已核实条件')
    return value


def candidate(row):
    try:
        value = source_snapshot(row)
        return dict(eligible=True, reason=None, time=value['time'], metric=value['metric'])
    except SourceUnavailable as exc:
        return dict(eligible=False, reason=exc.detail, time=None, metric=None)


class History:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            with conn:
                yield conn
        finally:
            conn.close()

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions(
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS runs(
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                    parent_run_id TEXT REFERENCES runs(id), question TEXT NOT NULL, clarification_answer TEXT,
                    model TEXT NOT NULL, config_json TEXT NOT NULL, status TEXT NOT NULL,
                    agent_session_dir TEXT NOT NULL UNIQUE, result_json TEXT, latency_s REAL, tokens INTEGER,
                    cost_estimate REAL, trace_id TEXT, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT, error_type TEXT, error_category TEXT);
                CREATE INDEX IF NOT EXISTS runs_session ON runs(session_id);
            """)
            # Existing app.db and fake.db both predate the error metadata columns.
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(runs)')}
            for column in ('error_type', 'error_category', 'context_run_id', 'context_snapshot'):
                if column not in columns:
                    db.execute(f'ALTER TABLE runs ADD COLUMN {column} TEXT')
            if 'dataset' not in columns:
                db.execute("ALTER TABLE runs ADD COLUMN dataset TEXT NOT NULL DEFAULT 'v1'")
            if 'error_category' not in columns:
                db.execute("""UPDATE runs SET error_category=CASE WHEN status='budget_exceeded' THEN 'budget'
                              ELSE COALESCE(json_extract(result_json,'$.state.error_category'),'agent') END,
                              error_type=CASE WHEN error NOT IN ('服务中断','运行失败') THEN error END
                              WHERE status IN ('error','budget_exceeded')""")
            db.execute("""UPDATE runs SET error_category='agent', status='error', error='服务中断', finished_at=CURRENT_TIMESTAMP
                          WHERE status IN ('running','queued')""")

    def create(self, question, model, configs, session_id=None, parent=None, answer=None, context_run_id=None, *, dataset='v1'):
        ids = []
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            frozen = None
            if context_run_id and not session_id:
                raise SourceUnavailable(422, '引用来源时必须提供会话')
            if parent:
                if db.execute('SELECT 1 FROM runs WHERE parent_run_id=?', (parent,)).fetchone():
                    raise AlreadyClarified
                origin = db.execute('SELECT * FROM runs WHERE id=? AND session_id=?', (parent, session_id)).fetchone()
                if origin is None:
                    raise SourceUnavailable(404, '来源运行不可用')
                if origin['dataset'] != dataset:
                    raise SourceUnavailable(409, '追问来源数据集与当前数据集不一致，不能沿用')
                context_run_id, frozen = origin['context_run_id'], origin['context_snapshot']
            elif context_run_id:
                origin = db.execute('SELECT * FROM runs WHERE id=? AND session_id=?', (context_run_id, session_id)).fetchone()
                if origin is None:
                    raise SourceUnavailable(404, '来源运行不可用')
                if origin['dataset'] != dataset:
                    raise SourceUnavailable(409, '追问来源数据集与当前数据集不一致，不能沿用')
                frozen = json.dumps(source_snapshot(dict(origin)), ensure_ascii=False)
            if session_id is None:
                session_id = uuid4().hex
                db.execute('INSERT INTO sessions(id,title) VALUES (?,?)', (session_id, question[:80]))
            elif not db.execute('SELECT 1 FROM sessions WHERE id=?', (session_id,)).fetchone():
                raise KeyError(session_id)
            for config in configs:
                rid = uuid4().hex
                db.execute("""INSERT INTO runs(id,session_id,parent_run_id,question,clarification_answer,
                              model,config_json,status,agent_session_dir,context_run_id,context_snapshot,dataset) VALUES (?,?,?,?,?,?,?,'queued',?,?,?,?)""",
                           (rid, session_id, parent, question, answer, model, json.dumps(config), 'web_' + rid, context_run_id, frozen, dataset))
                ids.append(rid)
        return session_id, ids

    def rows(self, sql, *params):
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, params)]

    def run(self, rid):
        rows = self.rows('SELECT * FROM runs WHERE id=?', rid)
        if not rows:
            raise KeyError(rid)
        row = rows[0]
        if row.get('dataset') == 'v1':
            row.pop('dataset')
        row['config'] = json.loads(row.pop('config_json'))
        row['result'] = json.loads(row.pop('result_json') or 'null')
        row['context_snapshot'] = json.loads(row.get('context_snapshot') or 'null')
        return row

    def update(self, rid, sql, *values):
        with self.connect() as db:
            db.execute('UPDATE runs SET ' + sql + ' WHERE id=?', (*values, rid))
