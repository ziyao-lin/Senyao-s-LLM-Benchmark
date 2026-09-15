import { useEffect, useMemo, useState } from 'react';
import ReactECharts from 'echarts-for-react';
import { ExternalLink, Info, RefreshCw, X } from 'lucide-react';
import Header from '../components/Header';
import {
  calculatedPrice,
  conversionLabel,
  formatMoney,
  formatUnitPrice,
  paretoFrontier,
  taskCost,
  type Benchmark,
  type ChartPoint,
  type ModelSelectionData,
  type Scenario,
  type SelectionModel,
} from '../lib/modelSelection';

const emptyData: ModelSelectionData = { updated_at: '', currency: 'CNY', models: [], benchmarks: [], scenarios: [] };

const vendorLogoFiles: Record<string, string> = {
  openai: 'openai.svg',
  anthropic: 'anthropic.svg',
  deepseek: 'deepseek.ico',
  xai: 'xai.png',
  xiaomi: 'xiaomi.png',
  zhipu: 'zhipu.png',
};

function vendorLogo(vendorKey: string): string {
  return `/vendor-logos/${vendorLogoFiles[vendorKey] || 'generic.svg'}`;
}

function modeLabel(mode: string): string {
  if (mode === 'identity') return '人民币原价';
  if (mode === 'exchange_rate') return '汇率换算';
  return '采购倍率';
}

function chartPoint(model: SelectionModel, score: number, scenario: Scenario): ChartPoint | null {
  const cost = taskCost(model, scenario);
  if (cost == null || cost <= 0) return null;
  return { model, score, cost, price: calculatedPrice(model), pareto: false };
}

function axisRange(points: ChartPoint[]): { min: number; max: number } {
  const costs = points.map((point) => point.cost).filter((value) => value > 0);
  if (!costs.length) return { min: 0.001, max: 1 };
  const min = Math.min(...costs);
  const max = Math.max(...costs);
  if (min === max) return { min: min / 2, max: max * 2 };
  return { min: min / 1.8, max: max * 1.8 };
}

function DetailDrawer({ point, benchmark, scenario, onClose }: { point: ChartPoint; benchmark: Benchmark; scenario: Scenario; onClose: () => void }) {
  const { model, price, cost } = point;
  const rawInput = model.input_cny ?? model.input_usd;
  const rawOutput = model.output_cny ?? model.output_usd;
  return <aside className="selection-drawer" aria-label={`${model.name} 模型详情`}>
    <div className="selection-drawer-head">
      <div className="selection-model-title">
        <img src={vendorLogo(model.vendor_key)} alt="" />
        <div><strong>{model.name}</strong><small>{model.vendor} · {model.family}</small></div>
      </div>
      <button className="icon-button" onClick={onClose} aria-label="关闭模型详情"><X size={18} /></button>
    </div>
    <div className="selection-drawer-body">
      <div className={`selection-status ${point.pareto ? 'is-frontier' : ''}`}><span>{point.pareto ? 'Pareto 前沿' : '被支配点'}</span><b>{point.score} {benchmark.unit}</b></div>
      <div className="selection-drawer-grid">
        <div><small>估算单任务成本</small><strong>{formatMoney(cost)}</strong></div>
        <div><small>上下文</small><strong>{model.context}</strong></div>
        <div><small>Input / 1M</small><strong>{formatUnitPrice(price.input)}</strong></div>
        <div><small>Output / 1M</small><strong>{formatUnitPrice(price.output)}</strong></div>
      </div>
      <section className="selection-drawer-section"><h3>采购口径</h3><p>{conversionLabel(model)}</p><p className="selection-raw-price">原始 input {rawInput == null ? '—' : `${rawInput} ${price.inputCurrency}`} · output {rawOutput == null ? '—' : `${rawOutput} ${price.inputCurrency}`}</p><p className="selection-raw-price">模式：{modeLabel(model.conversion.mode)} · {model.conversion.mode === 'direct_multiplier' ? `倍率 ${model.conversion.multiplier}` : '按数据文件计算'}</p></section>
      <section className="selection-drawer-section"><h3>任务画像</h3><p>{scenario.input_tokens.toLocaleString()} input · {scenario.cached_tokens.toLocaleString()} cache · {scenario.output_tokens.toLocaleString()} output · 预期重试 {scenario.expected_retries} 次</p></section>
      <section className="selection-drawer-section"><h3>适合</h3><div className="selection-tags">{model.good_for.map((item) => <span className="selection-tag good" key={item}>{item}</span>)}</div><h3 className="selection-subhead">谨慎使用</h3><div className="selection-tags">{model.avoid_for.map((item) => <span className="selection-tag caution" key={item}>{item}</span>)}</div></section>
      <section className="selection-drawer-section"><h3>数据说明</h3><p>{model.source_note}</p><p>{benchmark.source_note}</p><a className="selection-source-link" href="#selection-data-note"><ExternalLink size={14} />查看页面数据口径</a></section>
    </div>
  </aside>;
}

export default function ModelSelectionPage() {
  const [data, setData] = useState<ModelSelectionData>(emptyData);
  const [selectedBenchmarkId, setSelectedBenchmarkId] = useState('aaii');
  const [selectedPoint, setSelectedPoint] = useState<ChartPoint | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = () => {
    setLoading(true);
    setError('');
    fetch('/data/model-selection.json', { cache: 'no-store' })
      .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json() as Promise<ModelSelectionData>; })
      .then((next) => { setData(next); setSelectedBenchmarkId((current) => next.benchmarks.some((item) => item.id === current) ? current : next.benchmarks[0]?.id || ''); })
      .catch((reason) => setError(`模型选型数据加载失败：${reason?.message || String(reason)}`))
      .finally(() => setLoading(false));
  };

  useEffect(() => { load(); }, []);

  const benchmark = data.benchmarks.find((item) => item.id === selectedBenchmarkId) ?? data.benchmarks[0];
  const scenario = data.scenarios.find((item) => item.benchmark_id === benchmark?.id);
  const points = useMemo(() => {
    if (!scenario) return [];
    return data.models.flatMap((model) => {
      const score = scenario.scores[model.id];
      return score == null ? [] : [chartPoint(model, score, scenario)].filter((point): point is ChartPoint => Boolean(point));
    });
  }, [data.models, scenario]);
  const frontier = useMemo(() => paretoFrontier(points), [points]);
  const frontierIds = useMemo(() => new Set(frontier.map((point) => point.model.id)), [frontier]);
  const chartPoints = useMemo(() => points.map((point) => ({ ...point, pareto: frontierIds.has(point.model.id) })), [frontierIds, points]);
  const ranges = useMemo(() => axisRange(chartPoints), [chartPoints]);
  const scoredCount = scenario ? data.models.filter((model) => {
    const score = scenario.scores[model.id];
    return score != null && Number.isFinite(score);
  }).length : 0;
  const missingScoreCount = Math.max(0, data.models.length - scoredCount);
  const missingPriceCount = Math.max(0, scoredCount - chartPoints.length);

  const chartOption = useMemo(() => {
    const line = frontier.map((point) => [point.cost, point.score]);
    const scatterData = chartPoints.map((point) => ({ ...point, value: [point.cost, point.score] }));
    return {
      animationDuration: 650,
      animationDurationUpdate: 450,
      grid: { left: 68, right: 32, top: 34, bottom: 64 },
      tooltip: {
        trigger: 'item',
        backgroundColor: '#fffdf6',
        borderColor: '#1d241b',
        borderWidth: 2,
        textStyle: { color: '#182016', fontFamily: 'UiSerif, sans-serif' },
        formatter: (params: { data?: ChartPoint; seriesName?: string }) => {
          if (!params.data || params.seriesName === 'Pareto 前沿') return '';
          const point = params.data;
          return `<strong>${point.model.name}</strong><br/>${point.model.vendor} · ${point.pareto ? 'Pareto 前沿' : '被支配点'}<br/>成本：${formatMoney(point.cost)}<br/>${benchmark?.name || '指标'}：${point.score}`;
        },
      },
      xAxis: { type: 'log', min: ranges.min, max: ranges.max, name: '预计单任务成本（人民币，对数轴）', nameLocation: 'middle', nameGap: 42, nameTextStyle: { fontWeight: 800 }, axisLabel: { formatter: (value: number) => formatMoney(value) }, splitLine: { lineStyle: { color: '#ded8cc', type: 'dashed' } } },
      yAxis: { type: 'value', name: benchmark?.label || '指标', nameLocation: 'middle', nameGap: 52, scale: true, nameTextStyle: { fontWeight: 800 }, splitLine: { lineStyle: { color: '#ded8cc', type: 'dashed' } } },
      series: [
        { name: '模型', type: 'scatter', symbol: (value: unknown, params: { data?: ChartPoint }) => `image://${vendorLogo(params.data?.model.vendor_key || 'generic')}`, symbolSize: (value: unknown, params: { data?: ChartPoint }) => params.data?.pareto ? 34 : 27, data: scatterData, itemStyle: { opacity: 0.78, borderColor: '#1d241b', borderWidth: 1 }, emphasis: { scale: 1.25, itemStyle: { opacity: 1, borderWidth: 2, shadowBlur: 12, shadowColor: 'rgba(29,36,27,.25)' } }, label: { show: false } },
        { name: 'Pareto 前沿', type: 'line', data: line, symbol: 'none', lineStyle: { color: '#1d241b', width: 2, type: 'dashed' }, tooltip: { show: false }, z: 0 },
      ],
    };
  }, [benchmark, chartPoints, frontier, ranges]);

  const onEvents = { click: (params: { seriesName?: string; data?: ChartPoint }) => { if (params.seriesName === '模型' && params.data) setSelectedPoint(params.data); } };

  return <section className="selection-page">
    <Header title="场景化模型选型" sub="用实际采购口径比较不同任务场景的能力与成本；外部 benchmark 数据保持来源和版本边界。" action={<button onClick={load} disabled={loading}><RefreshCw size={16} className={loading ? 'spin' : ''} />刷新数据</button>} />
    {error && <p className="notice selection-error">{error}</p>}
    <div className="selection-intro"><div><span className="selection-eyebrow">MODEL SELECTION / PARETO</span><h2>把模型选择放回真实工作流</h2><p>选择一个任务场景，查看该场景的能力指标与预计单任务成本。前沿线只表达“更便宜且不更弱”的候选集合，不替你隐藏 specialization。</p></div><div className="selection-meta"><span>数据更新时间</span><strong>{data.updated_at || '—'}</strong><small>静态 JSON · 人工维护</small></div></div>
    <div className="selection-tabs" role="tablist" aria-label="任务场景">{data.benchmarks.map((item) => <button key={item.id} role="tab" aria-selected={item.id === selectedBenchmarkId} className={item.id === selectedBenchmarkId ? 'active' : ''} onClick={() => { setSelectedBenchmarkId(item.id); setSelectedPoint(null); }}><span>{item.label}</span><small>{item.name}</small></button>)}</div>
    {benchmark && scenario && <><div className="selection-context"><div><strong>{benchmark.name}</strong><span>{benchmark.description}</span></div><div className="selection-context-stats"><span><b>{chartPoints.length}</b> 个可比较模型</span><span><b>{frontier.length}</b> 个前沿点</span><span><b>{missingScoreCount}</b> 个缺少分数</span><span><b>{missingPriceCount}</b> 个缺少价格</span></div></div>
      {chartPoints.length ? <div className="selection-layout"><div className="selection-chart-panel"><div className="selection-chart-head"><div><h3>成本－能力 Pareto frontier</h3><small>{scenario.score_note || benchmark.source_note}</small></div><div className="selection-legend"><span><i className="legend-line" />Pareto 前沿</span><span><i className="legend-dot frontier-dot" />前沿点</span><span><i className="legend-dot muted-dot" />被支配点</span></div></div><ReactECharts option={chartOption} onEvents={onEvents} notMerge style={{ height: 'min(58vw, 560px)', minHeight: 360 }} /></div><div className="selection-frontier-panel"><div className="selection-frontier-heading"><div><span className="selection-eyebrow">FRONTIER</span><h3>当前价格帕累托前沿</h3></div><Info size={17} /></div><p>按预计单任务成本从低到高排列。点击模型点可查看完整采购口径。</p><ol>{frontier.map((point, index) => <li key={point.model.id} className={selectedPoint?.model.id === point.model.id ? 'selected' : ''} onClick={() => setSelectedPoint(point)}><span className="frontier-rank">{String(index + 1).padStart(2, '0')}</span><img src={vendorLogo(point.model.vendor_key)} alt="" /><span className="frontier-name"><b>{point.model.name}</b><small>{point.model.vendor}</small></span><strong>{formatMoney(point.cost)}</strong></li>)}</ol></div></div> : scoredCount > 0 ? <div className="selection-empty"><span className="empty-glyph">¥</span><strong>已录入 {scoredCount} 个 benchmark 分数，但缺少采购价格</strong><p>当前模型的 input / output / cache 采购价尚未录入，无法计算实际单任务成本，因此暂不绘制成本 Pareto 图。补齐价格后会自动显示。</p></div> : <div className="selection-empty"><span className="empty-glyph">∅</span><strong>这个场景还没有可比较的外部成绩</strong><p>数据文件已经预留了场景、价格画像和来源字段。录入 benchmark 分数后，这里会自动生成 Pareto 图。</p></div>}
      {(missingScoreCount > 0 || missingPriceCount > 0) && <div className="selection-note" id="selection-data-note"><Info size={16} /><span>{missingScoreCount > 0 && `${missingScoreCount} 个模型缺少当前场景的 benchmark 分数，`} {missingPriceCount > 0 && `${missingPriceCount} 个模型已有分数但缺少采购价格，`}未参与当前 Pareto 排序。价格和 benchmark 版本应在静态 JSON 中分别维护。</span></div>}
    </>}
    {selectedPoint && benchmark && scenario && <DetailDrawer point={selectedPoint} benchmark={benchmark} scenario={scenario} onClose={() => setSelectedPoint(null)} />}
  </section>;
}
