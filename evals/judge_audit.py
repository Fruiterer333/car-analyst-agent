"""车辆拍卖领域评分调用的独立审计记录。"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path


current_audit = ContextVar('judge_audit', default=None)


class JudgeAudit:
    def __init__(self, directory, task_id, repeat, run_id):
        self.path = Path(directory) / 'judge_audit' / f'{run_id}.jsonl'
        self.identity = dict(task_id=task_id, repeat=repeat, run_id=run_id)
        self.attempt = 0
        self.previous_error = None

    def begin(self):
        self.attempt += 1
        self.write(event='attempt_started')

    def failed(self, error):
        self.previous_error = f'{type(error).__name__}: {error}'
        self.write(event='validation_failed', error=self.previous_error)

    def write(self, **data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({**self.identity, 'attempt': self.attempt, **data}, ensure_ascii=False) + '\n')


def record_raw(reply):
    audit = current_audit.get()
    if audit is not None and audit.attempt:
        value = reply.model_dump(mode='json') if hasattr(reply, 'model_dump') else reply
        audit.write(event='raw_reply', raw_reply=value)


@contextmanager
def audit_scope(directory, task_id, repeat, run_id):
    audit = JudgeAudit(directory, task_id, repeat, run_id)
    token = current_audit.set(audit)
    try:
        yield audit
    finally:
        current_audit.reset(token)
