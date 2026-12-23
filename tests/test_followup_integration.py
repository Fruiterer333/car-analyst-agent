"""追问来源隔离、冻结、澄清续接与无额外调用。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sqlite3
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from agent.context import clarify_text, question_text
from agent.followup import context_block
from agent.models import AgentConfig
from agent.run import run_agent
from server.main import create_app
from server.store import AlreadyClarified, History, SourceUnavailable, candidate
from test_agent import FakeLLM, FakeTools, SCHEMAS, complete, normal_script, plan, chat
from test_followup import source, state
from test_server import LoggedTools, fake_model, setup_root, finish


def agent(script=None, **config):
    tools = FakeTools(); llm = FakeLLM(script or normal_script())
    result = run_agent('那 Altima 呢？', AgentConfig(model='fake', **config), tools, llm,
                       tool_schemas=SCHEMAS, followup_context=source())
    return result, llm, tools


def test_all_stages_identical_block_and_metric_query():
    result, llm, tools = agent()
    block = context_block(dict(followup_context=source()))
    assert block in llm.calls[0]['user']
    assert block in json.loads(llm.calls[1]['user'])['question']
    assert block in json.loads(llm.calls[2]['messages'][1]['content'])['question']
    assert all('不能进入模型的原问题' not in json.dumps(c, default=str, ensure_ascii=False) for c in llm.calls)
    assert len(llm.calls) == 5
    queries = [args['query'] for name,args in tools.calls if name == 'metrics_lookup']
    assert queries == ['那 Altima 呢？ 成交量', '均价']
    assert result.state['followup']['time']['silent_expansion'] is True


def test_conflict_uses_existing_llm_clarification():
    decision = dict(needs_clarification=True, request=dict(ambiguity_type='time_range', question='指哪个时间？', options=['90天', '全部数据']))
    llm = FakeLLM([complete(decision)]); tools = FakeTools()
    result = run_agent('去年同期呢？', AgentConfig(model='fake'), tools, llm,
                       tool_schemas=SCHEMAS, followup_context=source())
    assert result.status == 'clarification_needed'
    assert result.state['followup']['time']['status'] == 'pending'
    assert '2015-04-23' in llm.calls[0]['user']
    assert len(llm.calls) == 1
    assert not [name for name,_ in tools.calls if name == 'run_sql']


@pytest.mark.parametrize('time', [source()['time'], None])
def test_no_clarify_omits_conflicting_time(time):
    snap = source(); snap['time'] = time
    llm = FakeLLM(normal_script(clarify=False))
    result = run_agent('去年同期呢？', AgentConfig(model='fake', clarify=False), FakeTools(), llm,
                       tool_schemas=SCHEMAS, followup_context=snap)
    assert '2015-04-23' not in json.dumps(llm.calls, default=str)
    assert result.state['followup']['time']['status'] == ('unknown' if time else 'absent')


def test_supplement_keeps_snapshot_and_overrides():
    snap = source(); original = deepcopy(snap)
    llm = FakeLLM(normal_script(clarify=False))
    result = run_agent('那 Altima 呢？', AgentConfig(model='fake'), FakeTools(), llm, '改成全部数据均价',
                       tool_schemas=SCHEMAS, followup_context=snap)
    assert result.state['followup_context'] == original == snap
    assert result.state['followup']['time']['status'] == 'overridden'
    assert result.state['followup']['metric']['status'] == 'overridden'
    assert context_block(dict(followup_context=snap, question='那 Altima 呢？', clarification_answer='改成全部数据均价')) in json.loads(llm.calls[0]['user'])['question']


@pytest.mark.parametrize('mode', ['budget', 'error'])
def test_stopped_runs_have_audit(mode):
    config = AgentConfig(model='fake', clarify=False, max_llm_calls=1 if mode=='budget' else 20)
    script = [plan()] if mode=='budget' else [plan()]+[chat('run_sql')]*3
    llm = FakeLLM(script)
    result = run_agent('那 Altima 呢？', config, FakeTools(failures=3), llm,
                       tool_schemas=SCHEMAS, followup_context=source())
    assert result.state['followup']['time']['status'] == 'unknown'
    assert result.state['followup']['metric']['status'] == 'unknown'


def test_no_reference_clarify_retains_original_even_with_supplement():
    s = dict(question=' 原始\n问题 ', clarification_answer='补充')
    assert clarify_text(s).encode() == s['question'].encode()
    assert question_text(s) == ' 原始\n问题 \n用户补充说明：补充'


@pytest.fixture
def history(tmp_path):
    h = History(tmp_path/'history.db'); h.start(); return h


def seed(h, sid=None, **updates):
    sid, ids = h.create('来源问题', 'fake', [{}], sid)
    s = state(); s['answer']['confidence'] = 'high'
    s.update(updates.pop('state', {}))
    h.update(ids[0], "status=?,result_json=?,finished_at='done'", updates.get('status','answered'), json.dumps(dict(state=s)))
    return sid, ids[0]


@pytest.mark.parametrize('status', ['running', 'queued', 'clarification_needed', 'budget_exceeded', 'error'])
def test_ineligible_status(history, status):
    sid, rid = seed(history, status=status)
    with pytest.raises(SourceUnavailable) as error:
        history.create('q','fake',[{}],sid,context_run_id=rid)
    assert error.value.status == 409


def test_source_errors_and_candidate(history):
    sid, rid = seed(history)
    assert candidate(history.run(rid))['eligible']
    other, _ = seed(history)
    errors=[]
    for source_id, session_id in [('missing',sid),(rid,other),(rid,'missing')]:
        with pytest.raises(SourceUnavailable) as exc:
            history.create('q','fake',[{}],session_id,context_run_id=source_id)
        errors.append((exc.value.status,exc.value.detail))
    assert errors == [(404,'来源运行不可用')]*3
    with pytest.raises(SourceUnavailable) as exc:
        history.create('q','fake',[{}],context_run_id=rid)
    assert exc.value.status == 422
    for updates in [dict(answer={'confidence':'low'}),dict(steps=[])]:
        sid,rid=seed(history,state=updates)
        assert not candidate(history.run(rid))['eligible']
        with pytest.raises(SourceUnavailable) as exc:
            history.create('q','fake',[{}],sid,context_run_id=rid)
        assert exc.value.status == 409


def test_frozen_snapshot_and_clarification_roundtrip(history):
    sid,rid=seed(history)
    _, ids=history.create('追问','fake',[{}],sid,context_run_id=rid)
    child=history.run(ids[0]); frozen=deepcopy(child['context_snapshot'])
    history.update(rid,"result_json='null',question='已经变化'")
    seed(history,sid)
    assert history.run(ids[0])['context_snapshot']==frozen
    _, continued=history.create('追问','fake',[{}],sid,parent=ids[0],answer='最近30天')
    row=history.run(continued[0])
    assert row['context_run_id']==rid and row['context_snapshot']==frozen
    assert row['parent_run_id']==ids[0]
    with pytest.raises(AlreadyClarified):
        history.create('追问','fake',[{}],sid,parent=ids[0],answer='全部数据')


def test_parallel_references_stay_separate(history):
    sid,a=seed(history); _,b=seed(history,sid)
    barrier=Barrier(2)
    def create(rid):
        barrier.wait()
        _, ids=history.create('q','fake',[{}],sid,context_run_id=rid)
        return history.run(ids[0])
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows=list(pool.map(create,[a,b]))
    assert [r['context_run_id'] for r in rows]==[a,b]
    assert [r['context_snapshot']['source_run_id'] for r in rows]==[a,b]


def test_old_database_migrates_idempotently(tmp_path):
    h=History(tmp_path/'old.db')
    with sqlite3.connect(h.path) as db:
        db.executescript("""CREATE TABLE sessions(id TEXT PRIMARY KEY,title TEXT,created_at TEXT);
        CREATE TABLE runs(id TEXT PRIMARY KEY,session_id TEXT,parent_run_id TEXT,question TEXT,
        clarification_answer TEXT,model TEXT,config_json TEXT,status TEXT,agent_session_dir TEXT,
        result_json TEXT,latency_s REAL,tokens INTEGER,cost_estimate REAL,trace_id TEXT,error TEXT,
        created_at TEXT,finished_at TEXT,error_type TEXT,error_category TEXT);
        INSERT INTO sessions VALUES('s','old',NULL);
        INSERT INTO runs(id,session_id,question,config_json,status) VALUES('r','s','old','{}','answered');""")
    h.start(); h.start()
    assert h.run('r')['context_snapshot'] is None and h.run('r')['context_run_id'] is None


def test_http_reference_validation_and_history(tmp_path):
    setup_root(tmp_path)
    app=create_app(root=tmp_path,llm_factory=fake_model,tool_factory=LoggedTools)
    with TestClient(app) as c:
        h=History(tmp_path/'server/data/app.db'); sid,rid=seed(h)
        base=dict(question='那 Altima 呢？', model='deepseek',context_run_id=rid)
        assert c.post('/api/runs',json=base).status_code==422
        assert c.post('/api/compare',json={**base,'configs':[{},{}]}).status_code==422
        responses=[c.post('/api/runs',json={**base,'session_id':sid,'context_run_id':'missing'}),
                   c.post('/api/runs',json={**base,'session_id':'other'})]
        assert [(r.status_code,r.json()) for r in responses]==[(404,{'detail':'来源运行不可用'})]*2
        response=c.post('/api/runs',json={**base,'session_id':sid})
        assert response.status_code==202
        row=finish(c,response.json()['run_id'])
        assert row['context_run_id']==rid and row['result']['state']['followup']
        rows=c.get('/api/sessions/'+sid).json()['runs']
        assert rows[-1]['context_run_id']==rid
        assert set(rows[-1]) == {'id','question','status','parent_run_id','model','created_at','context_run_id'}
        assert c.get('/api/runs/'+rows[-1]['id']).json()['context_snapshot']==row['context_snapshot']
        assert c.get('/api/runs/'+rid).json()['followup_candidate']['eligible']


def test_fake_mode_rejects_reference(tmp_path):
    setup_root(tmp_path)
    with TestClient(create_app(root=tmp_path,fake=True,llm_factory=fake_model,tool_factory=LoggedTools)) as c:
        h=History(tmp_path/'server/data/fake.db'); sid,rid=seed(h)
        assert not c.get('/api/runs/'+rid).json()['followup_candidate']['eligible']
        response=c.post('/api/runs',json=dict(question='q',model='demo',session_id=sid,context_run_id=rid))
        assert response.status_code==409
        assert 'followup' not in h.run(rid)['result']['state']
