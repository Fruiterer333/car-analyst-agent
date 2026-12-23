import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { ChatWorkspace } from './components/ChatWorkspace';
import { RunTurnCard } from './components/RunTurnCard';
import { followupLines } from './followup';
import { mapRun, DEFAULT_AGENT_CONFIG, type RunRecord, type MetaInfo } from './api';
import type { FollowupStatus, Run } from '../api';

afterEach(cleanup);
beforeAll(() => {
  Element.prototype.scrollTo = vi.fn();
  window.matchMedia = vi.fn().mockImplementation(() => ({matches:false, addListener:vi.fn(),removeListener:vi.fn()}));
});
const source: RunRecord = {id:'source', session_id:'s', question:'最近90天成交量', status:'answered',
  answer:{conclusion:'来源回答',confidence:'high'}, steps:[], charts:[],sqlQueries:[],resultRefs:[],
  followupCandidate:{eligible:true,reason:null,time:{start:'2015-04-23',end:'2015-07-21'},metric:{id:'deal_count',label:'成交量'}}};
const meta: MetaInfo = {models:[{id:'fake',label:'测试'}],default_model:'fake',default_config:DEFAULT_AGENT_CONFIG,
  coverage:{},sparse_periods:[],example_questions:[]};
const workspaceProps = {sessionId:'s',sessionTitle:'测试会话',runs:[source],meta,selectedModel:'fake',config:DEFAULT_AGENT_CONFIG,
  isBusy:false,onChangeModel:vi.fn(),onChangeConfig:vi.fn(),onSubmitQuestion:vi.fn(),onSelectClarification:vi.fn(),onOpenDataRef:vi.fn()};

it('引用标签可取消，提交一次后清除，后续普通输入不带引用', () => {
  const send=vi.fn(); const {container}=render(<ChatWorkspace {...workspaceProps} onSubmitQuestion={send}/>);
  fireEvent.click(screen.getByText('基于此追问'));
  expect(screen.getByText(/车型、地区等筛选条件不会自动带入/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText('取消引用'));
  expect(screen.queryByText(/将沿用/)).toBeNull();
  fireEvent.click(screen.getByText('基于此追问'));
  const input=container.querySelector('textarea')!;
  fireEvent.change(input,{target:{value:'那 Altima 呢？'}});
  fireEvent.keyDown(input,{key:'Enter',code:'Enter',charCode:13,keyCode:13});
  expect(send).toHaveBeenLastCalledWith('那 Altima 呢？','source');
  expect(screen.queryByText(/将沿用/)).toBeNull();
  fireEvent.change(input,{target:{value:'独立问题'}});
  fireEvent.keyDown(input,{key:'Enter',code:'Enter',keyCode:13});
  expect(send).toHaveBeenLastCalledWith('独立问题',undefined);
});

it.each(['switch','new','missing'])('切换、新建或来源消失清除标签：%s', (mode) => {
  const {rerender}=render(<ChatWorkspace {...workspaceProps}/>);
  fireEvent.click(screen.getByText('基于此追问'));
  rerender(<ChatWorkspace {...workspaceProps} sessionId={mode==='new'?null:mode==='switch'?'other':'s'} runs={mode==='missing'?[]:[source]}/>);
  expect(screen.queryByText(/将沿用/)).toBeNull();
  rerender(<ChatWorkspace {...workspaceProps}/>);
  expect(screen.queryByText(/将沿用/)).toBeNull();
});

it('离线演示隐藏按钮',()=>{
 render(<ChatWorkspace {...workspaceProps} meta={{...meta,fake:true}}/>);
 expect(screen.queryByText('基于此追问')).toBeNull();
});
it.each(['queued','running','clarification_needed','budget_exceeded','error','low','ineligible'])('不合格卡片隐藏按钮：%s', mode=>{
 const run={...source,...(mode==='low'?{answer:{conclusion:'q',confidence:'low'}}:mode==='ineligible'?{followupCandidate:{...source.followupCandidate!,eligible:false}}:{status:mode as RunRecord['status']})};
 render(<RunTurnCard run={run} onFollowup={vi.fn()} onSelectClarification={vi.fn()} onRetryQuestion={vi.fn()} onEditQuestion={vi.fn()}/>);
 expect(screen.queryByText('基于此追问')).toBeNull();
});
it.each<FollowupStatus>(['inherited','overridden','not_used','unknown','absent','pending'])('沿用状态文案诚实：%s', status=>{
 const run:RunRecord={...source,contextRunId:'prior',followup:{source_run_id:'prior',time:{status,used:{start:'2015-04-23',end:'2015-07-21'},explicit:false,silent_expansion:false},metric:{status,used:'deal_count',explicit:false}}};
 const expected={inherited:'沿用时间',overridden:'时间已按本次问题改为',not_used:'未沿用时间',unknown:'时间沿用情况无法核实',absent:'上一条分析中时间无法核实，未沿用',pending:'时间待澄清'};
 expect(followupLines(run)[0].text).toContain(expected[status]);
 expect(followupLines(run)[0].warning).toBe(['not_used','unknown','absent'].includes(status));
});
it('mapRun 保留引用和审计；旧记录不制造引用',()=>{
 const raw={id:'r',question:'q',status:'answered',result:null} as Run;
 expect(mapRun(raw).contextRunId).toBeUndefined();
 const snapshot={source_run_id:'s',source_question:'来源',time:null,metric:{id:'deal_count',label:'成交量'}};
 expect(mapRun({...raw,context_run_id:'s',context_snapshot:snapshot,followup_candidate:source.followupCandidate}).contextSnapshot).toEqual(snapshot);
});

it('失败重试不携带已经选中的引用',()=>{
 const send=vi.fn(); const failed:RunRecord={...source,id:'failed',question:'失败问题',status:'error',answer:undefined};
 render(<ChatWorkspace {...workspaceProps} runs={[source,failed]} onSubmitQuestion={send}/>);
 fireEvent.click(screen.getByText('基于此追问'));
 fireEvent.click(screen.getByText('重新提交'));
 expect(send).toHaveBeenCalledWith('失败问题');
 expect(screen.queryByText(/将沿用/)).toBeNull();
});

it.each(['queued', 'running'] as const)('审计未产生时不显示未知警告：%s', status => {
  expect(followupLines({...source,contextRunId:'prior',status,followup:undefined})).toEqual([]);
});
it('指标已沿用但 used 为空时显示快照中文名', () => {
  const run:RunRecord={...source,contextRunId:'prior',
    contextSnapshot:{source_run_id:'prior',source_question:'q',time:null,metric:{id:'deal_count',label:'成交量'}},
    followup:{source_run_id:'prior',time:{status:'absent',used:null,explicit:false,silent_expansion:false},
      metric:{status:'inherited',used:null,explicit:false}}};
  expect(followupLines(run)[1]).toEqual({text:'沿用指标 成交量',warning:false});
});

it('明确改指标显示已改为，辅助样本量不显示沿用成交量',()=>{
 const run:RunRecord={...source,contextRunId:'prior',metricLabels:{avg_deal_price:'平均成交价'},
  contextSnapshot:{source_run_id:'prior',source_question:'q',time:null,metric:{id:'deal_count',label:'成交量'}},
  followup:{source_run_id:'prior',time:{status:'absent',used:null,explicit:false,silent_expansion:false},
   metric:{status:'overridden',used:'avg_deal_price',explicit:true}}};
 expect(followupLines(run)[1]).toEqual({text:'指标已改为 平均成交价',warning:false});
});
