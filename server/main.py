"""本地 Web 演示后端，启动方式为 python -m server.main。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Annotated

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
import pyarrow.parquet as pq
import yaml

from agent.llm import OpenAICompatLLM
from agent.models import AgentConfig
from agent.run import run_agent
from evals.report import costs
from evals.run import is_network_error, make_llm
from semantic.load import load_semantic
from tools.client import ToolClient
from tools.impl import CONNECTION_SETTINGS
from tools.result_store import as_frame, json_safe
from dataset import resolve_tool_profile
from langchain_core.runnables.config import ensure_config
from server.evaluation import eval_router
from server.overview import overview_router
from server.store import AlreadyClarified, History, SourceUnavailable, candidate

ROOT = Path(__file__).resolve().parents[1]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Options(BaseModel):
    model_config = ConfigDict(extra='forbid')
    semantic_layer: bool = True
    clarify: bool = True
    self_check: bool = True
    max_seconds: int = Field(default=120, gt=0, le=600)


class Question(BaseModel):
    model_config = ConfigDict(extra='forbid')
    question: Text
    model: Text
    dataset: Text | None = None


class Start(Question):
    config: Options = Field(default_factory=Options)
    session_id: Text | None = None
    context_run_id: Text | None = None


class Compare(Question):
    configs: list[Options] = Field(min_length=2, max_length=2)


class Clarify(BaseModel):
    answer: Text


def scrub(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, '[已隐藏]')
    elif isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    elif isinstance(value, dict):
        return {scrub(k, secrets): scrub(v, secrets) for k, v in value.items()}
    return value


class PhaseRecorder:
    """映射 Graph 节点到契约 phase，并为 trace_run 保留会话目录。"""
    def __init__(self, client):
        self.client = client
        self.store = client.store

    def call(self, name, args):
        node = ensure_config()['metadata'].get('langgraph_node')
        phase = {'clarify': 'prepare', 'plan': 'prepare', 'self_check': 'check'}.get(node, node)
        log = self.store.directory / 'tool_calls.jsonl'
        previous_size = log.stat().st_size if log.exists() else 0
        with (self.store.directory / 'phases.jsonl').open('a') as phases:
            offset = phases.tell()
            phases.write(json.dumps(phase) + '\n')
            phases.flush()
            try:
                return self.client.call(name, args)
            finally:
                # Each run has a single caller. A call that emitted no log must
                # not consume the phase belonging to the next valid tool row.
                if not log.exists() or log.stat().st_size == previous_size:
                    phases.truncate(offset)


def create_app(*, root=ROOT, llm_factory=OpenAICompatLLM, tool_factory=ToolClient, fake=False):
    root = Path(root).resolve()
    history = History(root / 'server/data' / ('fake.db' if fake else 'app.db'))
    db_path = root / 'data/car_sales.duckdb'
    runs = root / 'runs'
    semantic = root / 'semantic/metrics.yaml'

    def selected_profile(name=None):
        try:
            return resolve_tool_profile(name if name is not None else os.environ.get('DATASET', 'v1'))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def locations(profile):
        if profile.name == 'v1':
            return db_path, semantic
        from dataset.v2 import require_database
        database = root / profile.db_path
        require_database(database)
        return database, root / profile.semantic_path

    @asynccontextmanager
    async def lifespan(app):
        app.state.dataset_profile = resolve_tool_profile(os.environ.get('DATASET', 'v1'))
        locations(app.state.dataset_profile)
        backend = os.environ.get('TOOL_BACKEND', 'inprocess')
        if backend not in ('inprocess', 'mcp'):
            raise ValueError('TOOL_BACKEND 只允许 inprocess 或 mcp')
        app.state.tool_backend = backend
        if fake or os.environ.get('DEMO_LANGFUSE') != '1':
            for key in list(os.environ):
                if key.startswith('LANGFUSE_'):
                    del os.environ[key]
        history.start()
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='web-run') as pool:
            app.state.pool = pool
            yield

    app = FastAPI(lifespan=lifespan)
    app.include_router(eval_router(root))
    app.include_router(overview_router(db_path, semantic, select_dataset=lambda name: locations(selected_profile(name))))
    app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'],
                       allow_methods=['GET', 'POST'], allow_headers=['Content-Type'])

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({'detail': '请求参数无效'}, status_code=422)

    @app.exception_handler(sqlite3.Error)
    async def history_unavailable(request, exc):
        return JSONResponse({'detail': '会话数据库不可用'}, status_code=503)

    def registry():
        try:
            models = yaml.safe_load((root / 'config/models.yaml').read_text())['models']
            if not models or any(not isinstance(v['api_key_env'], str) for v in models.values()):
                raise ValueError
            if fake:
                return {'demo': dict(api_key_env='', price_currency='CNY',
                                     price_per_1m_input_tokens=0, price_per_1m_output_tokens=0)}
            return models
        except (OSError, KeyError, ValueError, TypeError, AttributeError, yaml.YAMLError):
            raise HTTPException(503, '模型注册表不可用') from None

    def coverage(dataset=None):
        profile = selected_profile(dataset)
        try:
            database, _ = locations(profile)
            with duckdb.connect(str(database), read_only=True, config=CONNECTION_SETTINGS) as db:
                meta = dict(db.execute('SELECT key,value FROM meta').fetchall())
            return dict(data_min_date=meta['data_min_date'], data_max_date=meta['data_max_date'],
                        sparse_periods=json.loads(meta['sparse_periods']))
        except ValueError as exc:
            if profile.name == 'v2':
                raise HTTPException(503, str(exc)) from None
            raise HTTPException(503, '销售数据库不可用') from None
        except (duckdb.Error, KeyError):
            raise HTTPException(503, '销售数据库不可用') from None

    def get_run(rid):
        try:
            row = history.run(rid)
            row['followup_candidate'] = (dict(eligible=False, reason='离线演示不支持追问', time=None, metric=None)
                                         if fake else candidate(row))
            return row
        except KeyError:
            raise HTTPException(404, '运行不存在') from None

    def execute(rid, price, secrets):
        started = time.monotonic()
        row = history.run(rid)
        history.update(rid, "status='running'")
        try:
            config = AgentConfig(model=row['model'], **row['config'])
            llm = make_llm(llm_factory, config.model)
            profile = resolve_tool_profile(row.get('dataset', 'v1'))
            database, semantic_path = locations(profile)
            client = (tool_factory(str(db_path), row['agent_session_dir'], backend=app.state.tool_backend,
                                   runs_dir=str(runs), semantic_path=str(semantic)) if profile.name == 'v1' else
                      tool_factory.for_profile(profile, db_path=str(database), session_id=row['agent_session_dir'],
                                               backend=app.state.tool_backend, runs_dir=str(runs), semantic_path=str(semantic_path)))
            with client:
                result = run_agent(row['question'], config, PhaseRecorder(client).call, llm, row['clarification_answer'],
                                   tool_schemas=client.tool_schemas(),
                                   profile=profile,
                                   **({'followup_context': row['context_snapshot']} if row.get('context_snapshot') else {}))
            safe_result = result.model_dump(mode='json')
            error_type = error_category = None
            if result.status in ('error', 'budget_exceeded'):
                state = safe_result['state']
                error = llm.last_error
                error_type = type(error).__name__ if error is not None else None
                error_category = ('budget' if result.status == 'budget_exceeded' else
                                  'network' if error is not None and is_network_error(error) else 'agent')
                state.update(error_category=error_category, error_type=error_type)
                reason = state.get('stop_reason') or ''
                failure = re.match(r'(.+?节点失败：\w+):', reason)
                if failure:
                    state['stop_reason'] = failure[1]
                    for field in ('conclusion', 'caveats'):
                        answer = state.get('answer')
                        if answer:
                            if field == 'conclusion':
                                answer[field] = answer[field].replace(reason, failure[1])
                            else:
                                answer[field] = [v.replace(reason, failure[1]) for v in answer[field]]
            payload = json.dumps(scrub(safe_result, secrets), ensure_ascii=False)
            budget = result.state['budget']
            usage = {k: budget.get(k + '_tokens', 0) for k in ('input', 'output', 'cache_hit')}
            cost = costs([{'tokens': usage}], price)['cached_total']
            history.update(rid, """status=?, result_json=?, latency_s=?, tokens=?, cost_estimate=?, trace_id=?,
                                   error_category=?, error_type=?, finished_at=CURRENT_TIMESTAMP""",
                           result.status, payload, result.latency_s, result.tokens, cost, result.trace_id,
                           error_category, error_type)
        except Exception as exc:
            history.update(rid, """status='error',error=?,error_type=?,error_category=?,latency_s=?,
                                   finished_at=CURRENT_TIMESTAMP""", type(exc).__name__, type(exc).__name__,
                           'network' if is_network_error(exc) else 'agent', time.monotonic() - started)

    def submit(question, model, configs, session=None, parent=None, answer=None, context_run_id=None, dataset=None):
        profile = selected_profile(dataset)
        try:
            locations(profile)
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from None
        if context_run_id and fake:
            raise HTTPException(409, '离线演示不支持追问')
        models = registry()
        names = [v['api_key_env'] for v in models.values()] + ['LANGFUSE_SECRET_KEY', 'LANGFUSE_PUBLIC_KEY']
        secrets = [os.environ[n] for n in names if os.environ.get(n)]
        if any(secret in question or secret in (answer or '') for secret in secrets):
            raise HTTPException(422, '输入含有服务端凭据')
        price = models.get(model)
        if price is None:
            raise HTTPException(422, '未知模型')
        try:
            session, ids = history.create(question, model, configs, session, parent, answer, context_run_id, dataset=profile.name)
        except SourceUnavailable as exc:
            raise HTTPException(exc.status, exc.detail) from None
        except KeyError:
            raise HTTPException(404, '会话不存在') from None
        except AlreadyClarified:
            raise HTTPException(409, '该运行已提交澄清') from None
        for rid in ids:
            app.state.pool.submit(execute, rid, price, secrets)
        return session, ids

    @app.get('/api/health')
    def health():
        status = {}
        for name, probe in [('database', coverage), ('registry', registry)]:
            try:
                probe()
                status[name] = True
            except HTTPException:
                status[name] = False
        try:
            history.rows('SELECT id FROM sessions LIMIT 1')
        except sqlite3.Error:
            status['database'] = False
        return JSONResponse(status, status_code=200 if all(status.values()) else 503)

    @app.get('/api/meta')
    def meta(dataset: str | None = None):
        profile = selected_profile(dataset)
        return dict(fake=fake, models={k: {'configured': fake or bool(os.getenv(v['api_key_env'])), 'currency': v.get('price_currency')} for k, v in registry().items()},
                    config=Options().model_dump(), **coverage(dataset), **({'dataset': profile.name} if profile.name != 'v1' else {}))

    @app.get('/api/metrics')
    def metrics(dataset: str | None = None):
        profile = selected_profile(dataset)
        try:
            if profile.name == 'v2':
                from dataset.v2_layer import load_layer
                _, path = locations(profile)
                layer = load_layer(path.parent)
                return layer.metrics.model_dump(include={'metrics', 'dimensions', 'tables', 'relationships', 'time_fields'})
            return load_semantic(semantic).model_dump(include={'metrics', 'dimensions'})
        except (OSError, ValueError, yaml.YAMLError):
            raise HTTPException(503, '语义字典不可用') from None

    @app.post('/api/runs', status_code=202)
    def start(body: Start):
        sid, ids = submit(body.question, body.model, [body.config.model_dump()], body.session_id, context_run_id=body.context_run_id, dataset=body.dataset)
        return dict(run_id=ids[0], session_id=sid, **({'dataset': 'v2'} if selected_profile(body.dataset).name == 'v2' else {}))

    @app.post('/api/compare', status_code=202)
    def compare(body: Compare):
        sid, ids = submit(body.question, body.model, [c.model_dump() for c in body.configs], dataset=body.dataset)
        return dict(run_ids=ids, session_id=sid, **({'dataset': 'v2'} if selected_profile(body.dataset).name == 'v2' else {}))

    @app.get('/api/runs/{rid}')
    def detail(rid: str):
        return get_run(rid)

    @app.post('/api/runs/{rid}/clarify', status_code=202)
    def clarify(rid: str, body: Clarify):
        row = get_run(rid)
        if row['status'] != 'clarification_needed':
            raise HTTPException(409, '该运行当前无需澄清')
        sid, ids = submit(row['question'], row['model'], [row['config']], row['session_id'], rid, body.answer, dataset=row.get('dataset', 'v1'))
        return dict(run_id=ids[0], session_id=sid, **({'dataset': 'v2'} if row.get('dataset') == 'v2' else {}))

    @app.get('/api/sessions')
    def sessions():
        return history.rows('SELECT * FROM sessions ORDER BY rowid DESC')

    @app.get('/api/sessions/{sid}')
    def session(sid: str):
        rows = history.rows('SELECT * FROM sessions WHERE id=?', sid)
        if not rows:
            raise HTTPException(404, '会话不存在')
        entries = history.rows(
            'SELECT id,question,status,parent_run_id,model,created_at,context_run_id,dataset FROM runs WHERE session_id=? ORDER BY rowid', sid)
        for entry in entries:
            if entry['dataset'] == 'v1':
                entry.pop('dataset')
        return dict(**rows[0], runs=entries)

    @app.get('/api/runs/{rid}/events')
    def events(rid: str):
        directory = get_run(rid)['agent_session_dir']
        path = runs / directory / 'tool_calls.jsonl'

        def event(name, data):
            return f'event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'

        async def stream():
            yield event('status', {'status': 'queued'})
            running = False
            offset = 0
            number = 0
            valid_calls = 0
            while True:
                row = await asyncio.to_thread(get_run, rid)
                status = row['status']
                if status != 'queued':
                    if not running:
                        running = True
                        yield event('status', {'status': 'running'})
                    if path.is_file():
                        with path.open('rb') as log:
                            log.seek(offset)
                            for line in log:
                                if not line.endswith(b'\n') and status == 'running':
                                    break
                                offset += len(line)
                                number += 1
                                try:
                                    call = json.loads(line)
                                    if not isinstance(call, dict) or not isinstance(call.get('tool'), str):
                                        raise ValueError
                                except (ValueError, UnicodeError):
                                    yield event('warning', dict(seq=number, message='已跳过无效的工具日志行'))
                                    continue
                                phase_file = path.with_name('phases.jsonl')
                                phases = phase_file.read_text().splitlines() if phase_file.exists() else []
                                phase = json.loads(phases[valid_calls]) if valid_calls < len(phases) else None
                                valid_calls += 1
                                yield event('tool_call', dict(seq=number, phase=phase) | {key: call.get(key) for key in
                                            ('ts', 'tool', 'elapsed_s', 'ok', 'error_type', 'result_ref')})
                    if status != 'running':
                        yield event('status', {'status': status})
                        summary = {k: row[k] for k in ('id', 'status', 'latency_s', 'tokens', 'cost_estimate', 'error')}
                        state = (row['result'] or {}).get('state', {})
                        summary.update(answer=state.get('answer'), clarification=state.get('clarification'))
                        if row.get('dataset') == 'v2':
                            summary['dataset'] = 'v2'
                        yield event('done', summary)
                        return
                await asyncio.sleep(0.1)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})

    def artifact(rid, folder, filename):
        directory = runs / get_run(rid)['agent_session_dir'] / folder
        path = directory / filename
        if path.resolve() != path or not path.is_file():
            raise HTTPException(404, '文件不存在')
        return path

    @app.get('/api/runs/{rid}/charts/{file}')
    def chart(rid: str, file: str):
        if not re.fullmatch(r'[0-9a-f]{32}\.png', file):
            raise HTTPException(422, '图表文件名无效')
        return FileResponse(artifact(rid, 'charts', file), media_type='image/png')

    @app.get('/api/runs/{rid}/results/{ref}')
    def preview(rid: str, ref: str, limit: Annotated[int, Query(ge=1, le=500)] = 50):
        if not re.fullmatch(r'r_[0-9a-f]{8}', ref):
            raise HTTPException(422, '结果引用无效')
        try:
            path = artifact(rid, 'results', ref + '.parquet')
        except HTTPException:
            frame = as_frame(json.loads(artifact(rid, 'results', ref + '.json').read_text())).head(limit)
            return dict(columns=list(frame.columns), rows=json_safe(frame.to_dict('records')))
        with pq.ParquetFile(path) as table:
            batch = next(table.iter_batches(batch_size=limit), None)
            return dict(columns=table.schema_arrow.names, rows=json_safe(batch.to_pylist()) if batch else [])

    return app


app = create_app()

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8000)
