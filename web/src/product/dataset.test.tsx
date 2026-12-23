import { afterEach, expect, it, vi } from 'vitest';
import { fetchMeta, fetchMetrics, fetchRun, submitRun, DEFAULT_AGENT_CONFIG } from './api';
import { followupLines } from './followup';

afterEach(() => vi.unstubAllGlobals());

it('按数据集读取目录并传递每次运行的选择', async () => {
  const fetcher = vi.fn(async (url: string) => ({ok:true, json:async () => url.includes('/metrics')
    ? {metrics:[{name:'avg_condition',label:'平均车况'}],dimensions:[],tables:[{name:'inspections'}],relationships:[],time_fields:[]}
    : {fake:true,dataset:'v2',models:{demo:{configured:true}},config:DEFAULT_AGENT_CONFIG,sparse_periods:[]}}));
  vi.stubGlobal('fetch',fetcher);
  expect((await fetchMeta('v2')).dataset).toBe('v2');
  expect((await fetchMetrics('v2')).tables).toEqual([{name:'inspections'}]);
  await submitRun({question:'车况',model:'demo',config:DEFAULT_AGENT_CONFIG,dataset:'v2'});
  expect(fetcher.mock.calls.map(call=>call[0])).toEqual(['/api/meta?dataset=v2','/api/metrics?dataset=v2','/api/runs']);
});

it('追问指标名来自当前数据集的目录', async () => {
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>({ok:true,json:async()=>url.includes('/metrics')
    ? {metrics:[{name:'avg_condition',label:'统一车况评分'}],dimensions:[]}
    : {id:'r',question:'车况',status:'answered',dataset:'v2',context_run_id:'source',result:{state:{steps:[],
      followup:{source_run_id:'source',time:{status:'absent',used:null},metric:{status:'overridden',used:'avg_condition'}}}}}})));
  const run=await fetchRun('r');
  expect(run.dataset).toBe('v2');
  expect(followupLines(run)[1].text).toBe('指标已改为 统一车况评分');
});
