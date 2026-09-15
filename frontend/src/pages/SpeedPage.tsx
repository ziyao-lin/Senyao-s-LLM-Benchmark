import { Fragment, useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Gauge, Play, RefreshCw, Square } from 'lucide-react';
import Header from '../components/Header';
import { api } from '../lib/api';
import type { SpeedModelGroup, SpeedPrompt, SpeedProvider, SpeedRow, SpeedRun, SpeedSample } from '../lib/types';

const TERMINAL = new Set(['completed', 'failed', 'cancelled']);
const labels: Record<string, string> = {
  pending: '等待中', running: '测试中', completed: '已完成', failed: '失败', cancelled: '已取消',
  valid: '有效', mixed: '部分有效', unavailable: '无法访问', forbidden: '无权限', incompatible: '参数不兼容',
  rate_limited: '频率受限', upstream_unavailable: '上游不可用', upstream_error: '上游错误',
  incomplete: '不完整', invalid: '不匹配', no_snapshot: '暂无快照', error: '请求错误',
};
function fmt(value: number | null | undefined, digits = 2) { return value === null || value === undefined || !Number.isFinite(value) ? '—' : value.toFixed(digits); }
function statusLabel(status: string) { return labels[status] || status; }
function avg(row: SpeedRow, key: 'ttft' | 'generation_time' | 'total_time' | 'chars_per_second' | 'tokens_per_second') { return row[key]?.mean ?? null; }
function sampleTitle(sample: SpeedSample) { return '第 ' + sample.repetition + ' 次 · ' + statusLabel(sample.status); }
function dateLabel(value: string | null | undefined) { return value ? new Date(value).toLocaleString() : '—'; }

export default function SpeedPage() {
  const [view, setView] = useState<'provider' | 'model'>('provider');
  const [prompt, setPrompt] = useState<SpeedPrompt | null>(null);
  const [providers, setProviders] = useState<SpeedProvider[]>([]);
  const [modelGroups, setModelGroups] = useState<SpeedModelGroup[]>([]);
  const [providerId, setProviderId] = useState('');
  const [modelKey, setModelKey] = useState('');
  const [selectedProviderIds, setSelectedProviderIds] = useState<number[]>([]);
  const [repeats, setRepeats] = useState('1');
  const [concurrency, setConcurrency] = useState('1');
  const [customConcurrency, setCustomConcurrency] = useState('1');
  const [history, setHistory] = useState<SpeedRun[]>([]);
  const [activeRun, setActiveRun] = useState<SpeedRun | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [snapshotLoading, setSnapshotLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const effectiveConcurrency = Math.max(1, Math.min(16, Number(concurrency === 'custom' ? customConcurrency : concurrency) || 1));

  const load = async () => {
    setLoading(true); setError('');
    try {
      const result = await Promise.all([api('/speed/prompt'), api('/speed/providers'), api('/speed/models'), api('/speed/runs')]);
      const nextPrompt = result[0] as SpeedPrompt;
      const nextProviders = Array.isArray(result[1]) ? result[1] as SpeedProvider[] : [];
      const nextGroups = Array.isArray(result[2]) ? result[2] as SpeedModelGroup[] : [];
      const nextHistory = Array.isArray(result[3]) ? result[3] as SpeedRun[] : [];
      if (!nextPrompt?.version || !Array.isArray(result[1]) || !Array.isArray(result[2]) || !Array.isArray(result[3])) throw new Error('测速 API 返回格式不正确，请确认后端服务已启动');
      setPrompt(nextPrompt); setProviders(nextProviders); setModelGroups(nextGroups); setHistory(nextHistory);
      setProviderId((current) => current || String(nextProviders.find((item) => item.enabled && item.model_count)?.id || ''));
      setModelKey((current) => current || nextGroups[0]?.model_id || '');
      setActiveRun((current) => current || nextHistory.find((item) => item.scope_type === 'provider') || nextHistory[0] || null);
    } catch (err: any) { setError(err?.message || String(err)); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); }, []);
  const selectedGroup = modelGroups.find((item) => item.model_id === modelKey);
  useEffect(() => {
    if (!selectedGroup) return;
    setSelectedProviderIds((current) => {
      const offered = selectedGroup.providers.map((item) => item.id);
      const retained = current.filter((id) => offered.includes(id));
      return retained.length ? retained : offered;
    });
  }, [modelKey, selectedGroup?.model_id]);
  const loadSnapshot = async () => {
    if (view !== 'model' || !modelKey || (activeRun?.source === 'live' && !TERMINAL.has(activeRun.status))) return;
    setSnapshotLoading(true); setError('');
    try {
      const ids = selectedProviderIds.join(',');
      const snapshot = await api('/speed/models/' + encodeURIComponent(modelKey) + '/snapshot?concurrency=' + effectiveConcurrency + (ids ? '&provider_ids=' + ids : '')) as SpeedRun;
      setActiveRun(snapshot); setExpanded(null);
    } catch (err: any) { setError(err?.message || String(err)); }
    finally { setSnapshotLoading(false); }
  };
  useEffect(() => { if (view === 'model' && modelKey && selectedProviderIds.length) void loadSnapshot(); }, [view, modelKey, selectedProviderIds.join(','), effectiveConcurrency]);
  useEffect(() => {
    if (!activeRun || activeRun.source !== 'live' || TERMINAL.has(activeRun.status)) return;
    const runId = activeRun.run_id;
    const tick = async () => {
      try { const next = await api('/speed/runs/' + runId) as SpeedRun; setActiveRun(next); if (TERMINAL.has(next.status)) setHistory(await api('/speed/runs') as SpeedRun[]); }
      catch (err: any) { setError(err?.message || String(err)); }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 1500);
    return () => window.clearInterval(timer);
  }, [activeRun?.run_id, activeRun?.status, activeRun?.source]);
  const selectedProvider = providers.find((item) => String(item.id) === providerId);
  const activeProviders = useMemo(() => selectedGroup?.providers || [], [selectedGroup]);
  const requestCount = view === 'provider' ? (selectedProvider?.model_count || 0) * Number(repeats || 1) : selectedProviderIds.length * Number(repeats || 1);
  const running = Boolean(activeRun?.source === 'live' && !TERMINAL.has(activeRun.status));
  const canStart = !busy && !running && (view === 'provider' ? Boolean(selectedProvider?.enabled && selectedProvider.model_count) : Boolean(modelKey && selectedProviderIds.length));
  const start = async () => {
    if (!canStart) return;
    setBusy(true); setError('');
    try {
      const body = view === 'provider' ? { scope_type: 'provider', provider_id: Number(providerId), repeats: Number(repeats), concurrency: effectiveConcurrency } : { scope_type: 'model', target_model_key: modelKey, provider_ids: selectedProviderIds, repeats: Number(repeats), concurrency: effectiveConcurrency };
      const created = await api('/speed/runs', { method: 'POST', body: JSON.stringify(body) }) as SpeedRun;
      setActiveRun(created); setHistory((items) => [created, ...items.filter((item) => item.run_id !== created.run_id)]); setExpanded(null);
    } catch (err: any) { setError(err?.message || String(err)); }
    finally { setBusy(false); }
  };
  const cancel = async () => {
    if (!activeRun || !running) return;
    setBusy(true);
    try { const next = await api('/speed/runs/' + activeRun.run_id + '/cancel', { method: 'POST' }) as SpeedRun; setActiveRun(next); setHistory((items) => [next, ...items.filter((item) => item.run_id !== next.run_id)]); }
    catch (err: any) { setError(err?.message || String(err)); }
    finally { setBusy(false); }
  };
  const selectHistory = async (runId: string) => { try { setActiveRun(await api('/speed/runs/' + runId) as SpeedRun); setExpanded(null); } catch (err: any) { setError(err?.message || String(err)); } };
  const rows = activeRun?.rows || [];
  const progress = activeRun?.progress;
  const sourceLabel = activeRun?.source === 'historical' ? '历史快照' : activeRun?.scope_type === 'model' ? '同步对比' : '实时运行';
  const toggleProvider = (id: number) => setSelectedProviderIds((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id]);

  return <section className="speed-page">
    <Header title="速度" sub="流式吞吐测试：同一份标准文本，按有效字符/s 排名；每次样本均可展开复查。" action={<button onClick={() => void load()} disabled={loading}><RefreshCw size={16}/>刷新</button>} />
    {error && <p className="notice">测速操作失败：{error}</p>}
    {loading && <p className="notice">正在加载测速配置…</p>}
    <div className="speed-perspective" role="tablist" aria-label="测速视角"><button className={view === 'provider' ? 'active' : ''} role="tab" aria-selected={view === 'provider'} onClick={() => setView('provider')}><span>按渠道</span><small>一个渠道的全部模型</small></button><button className={view === 'model' ? 'active' : ''} role="tab" aria-selected={view === 'model'} onClick={() => setView('model')}><span>按模型</span><small>同一 model_id 的渠道对比</small></button></div>
    <div className="speed-controls"><div className="speed-control-main"><div className="speed-control-heading"><Gauge size={22}/><div><b>{view === 'provider' ? '测试渠道内的全部模型' : '同步比较同一 model_id'}</b><small>固定最大输出 4096 token · 每轮按并发度执行</small></div></div>{view === 'provider' ? <label>渠道<select value={providerId} onChange={(event) => setProviderId(event.target.value)} disabled={running}><option value="">选择渠道</option>{providers.map((item) => <option key={item.id} value={item.id} disabled={!item.enabled || !item.model_count}>{item.name} · {item.model_count} 个启用模型</option>)}</select></label> : <label>model_id<select value={modelKey} onChange={(event) => setModelKey(event.target.value)} disabled={running}><option value="">选择 model_id</option>{modelGroups.map((item) => <option key={item.model_id} value={item.model_id}>{item.model_id} · {item.providers.length} 个渠道</option>)}</select></label>}<label>重复次数<select value={repeats} onChange={(event) => setRepeats(event.target.value)} disabled={running}><option value="1">单次</option><option value="3">3 次平均</option></select></label><label>并发度<select value={concurrency} onChange={(event) => setConcurrency(event.target.value)} disabled={running}><option value="1">1</option><option value="2">2</option><option value="4">4</option><option value="8">8</option><option value="custom">自定义</option></select>{concurrency === 'custom' && <input aria-label="自定义并发度" inputMode="numeric" min="1" max="16" value={customConcurrency} onChange={(event) => setCustomConcurrency(event.target.value)} disabled={running}/>}</label><div className="speed-estimate"><span>预计请求</span><strong>{requestCount || '—'}</strong><small>{view === 'provider' ? (selectedProvider ? selectedProvider.name + ' · ' + selectedProvider.model_count + ' 个模型' : '选择渠道后显示') : (selectedGroup ? selectedProviderIds.length + ' / ' + activeProviders.length + ' 个渠道' : '选择 model_id 后显示')} × {repeats} 轮</small></div><div className="inline speed-actions">{running ? <button className="danger" onClick={() => void cancel()} disabled={busy}><Square size={16}/>停止测速</button> : <button className="speed-start" onClick={() => void start()} disabled={!canStart}><Play size={17}/>开始测速</button>}</div></div><div className="speed-progress"><div className="speed-progress-head"><b>当前进度</b><span className="pill">{activeRun ? statusLabel(activeRun.status) : '空闲'}</span></div><div className="bar"><span style={{width: (progress?.percent || 0) + '%'}}/></div><strong>{progress ? progress.completed + '/' + progress.total + ' 个请求 · ' + fmt(progress.percent, 1) + '%' : '尚未开始'}</strong>{activeRun && activeRun.source === 'live' && <small>运行 ID：{activeRun.run_id}<br/>开始：{dateLabel(activeRun.started_at)}</small>}</div></div>
    {view === 'model' && selectedGroup && <div className="speed-provider-picks panel"><div><b>参与渠道</b><small>仅比较当前 model_id 下勾选的已启用渠道</small></div><div className="speed-provider-pick-list">{activeProviders.map((item) => <label key={item.id} className={selectedProviderIds.includes(item.id) ? 'on' : ''}><input type="checkbox" checked={selectedProviderIds.includes(item.id)} onChange={() => toggleProvider(item.id)} disabled={running}/><span>{item.name}</span></label>)}</div></div>}
    <div className="speed-results"><div className="speed-section-heading"><div><h3>结果矩阵</h3><p className="muted">{activeRun ? sourceLabel + ' · ' + (activeRun.scope_type === 'model' ? activeRun.target_model_key : activeRun.provider_name) + ' · ' + activeRun.repeats + ' 次重复 · 聚合值为平均' : '选择测试范围后开始测速，或切换到按模型查看历史快照'}</p></div>{snapshotLoading && <span className="muted">正在载入快照…</span>}</div>{rows.length ? <div className="matrix speed-table"><table><thead><tr><th>排名</th><th>{view === 'model' || activeRun?.scope_type === 'model' ? '渠道' : '模型'}</th><th>状态</th><th>有效样本</th><th>TTFT (s)</th><th>生成时长 (s)</th><th>总耗时 (s)</th><th>字符/s</th><th>token/s</th><th>完成度</th><th>波动</th><th>详情</th></tr></thead><tbody>{rows.map((row) => { const rowKey = row.row_key || String(row.model_id); return <Fragment key={rowKey}><tr className={expanded === rowKey ? 'is-expanded' : ''}><td className="speed-rank">{row.rank || '—'}</td><td><b>{row.model}</b><small>{row.model_api_id}</small></td><td><span className={'pill speed-status ' + row.status}>{statusLabel(row.status)}</span></td><td>{row.valid_count}/{row.sample_count}</td><td>{fmt(avg(row, 'ttft'))}</td><td>{fmt(avg(row, 'generation_time'))}</td><td>{fmt(avg(row, 'total_time'))}</td><td className="speed-primary">{fmt(avg(row, 'chars_per_second'))}</td><td>{fmt(avg(row, 'tokens_per_second'))}</td><td>{fmt(row.completion_rate * 100, 1)}%</td><td>{fmt(row.chars_per_second?.stddev)}</td><td><button className="icon-button" title="查看样本和复现信息" aria-label="查看样本和复现信息" onClick={() => setExpanded(expanded === rowKey ? null : rowKey)}>{expanded === rowKey ? <ChevronUp size={16}/> : <ChevronDown size={16}/>}</button></td></tr>{expanded === rowKey && <tr><td colSpan={12}><div className="speed-samples"><details className="speed-repro"><summary>运行与复现信息</summary><div className="speed-repro-grid"><span>运行 ID <b>{activeRun?.run_id || '—'}</b></span><span>来源 <b>{sourceLabel}</b></span><span>采样时间 <b>{dateLabel(activeRun?.finished_at)}</b></span><span>prompt <b>{activeRun?.prompt_version || prompt?.version || '—'} · {(activeRun?.prompt_hash || prompt?.hash || '').slice(0, 16)}…</b></span><span>最大输出 <b>4096</b></span><span>并发度 <b>{activeRun?.concurrency || 1}</b></span><span>重复次数 <b>{activeRun?.repeats || 1}</b></span></div></details>{row.samples.map((sample) => <div className="speed-sample" key={sample.id}><div><b>{sampleTitle(sample)}</b><small>{sample.error || ('输出 ' + (sample.output_chars ?? 0) + '/' + sample.expected_chars + ' 字 · 尝试 ' + sample.attempt_count)}</small>{(sample.http_status || sample.upstream_error_type || sample.upstream_error_code || sample.upstream_request_id) && <div className="speed-upstream-error"><strong>上游错误</strong><span>HTTP {sample.http_status || '—'}{sample.upstream_error_type ? ' · ' + sample.upstream_error_type : ''}{sample.upstream_error_code ? ' · ' + sample.upstream_error_code : ''}</span>{sample.upstream_request_id && <small>request id：{sample.upstream_request_id}</small>}</div>}</div><div className="speed-sample-metrics"><span>TTFT <b>{fmt(sample.ttft)}</b></span><span>字符/s <b>{fmt(sample.chars_per_second)}</b></span><span>token/s <b>{fmt(sample.tokens_per_second)}</b></span><span>总耗时 <b>{fmt(sample.total_time)}</b></span><details><summary>采样时间</summary><small>开始：{dateLabel(sample.started_at)}<br/>结束：{dateLabel(sample.finished_at)}<br/>finish_reason：{sample.finish_reason || '—'}</small></details></div></div>)}</div></td></tr>}</Fragment>; })}</tbody></table></div> : <p className="muted">{view === 'model' && snapshotLoading ? '正在载入历史快照…' : '尚无结果。选择测试范围后点击“开始测速”。'}</p>}</div>
    <div className="speed-history panel"><div className="speed-section-heading"><div><h3>历史测速</h3><p className="muted">最近保留 30 次运行；按模型视角优先复用兼容的历史样本。</p></div></div>{history.length ? <div className="speed-history-list">{history.map((run) => <button key={run.run_id} className={'speed-history-item ' + (activeRun?.run_id === run.run_id ? 'on' : '')} onClick={() => void selectHistory(run.run_id)}><span><b>{run.scope_type === 'model' ? '按模型 · ' + (run.target_model_key || '—') : run.provider_name}</b><small>{dateLabel(run.created_at)} · {run.repeats} 次 · 并发 {run.concurrency || 1} · {run.progress.total} 请求</small></span><span className={'pill speed-status ' + run.status}>{statusLabel(run.status)}</span></button>)}</div> : <p className="muted">暂无历史记录。</p>}</div>
  </section>;
}
