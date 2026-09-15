export type ConversionMode = 'identity' | 'direct_multiplier' | 'exchange_rate';

export type Pricing = {
  input_usd?: number;
  output_usd?: number;
  cache_usd?: number;
  input_cny?: number;
  output_cny?: number;
  cache_cny?: number;
  conversion: { mode: ConversionMode; multiplier: number; exchange_rate?: number };
};

export type SelectionModel = {
  id: string;
  name: string;
  family: string;
  vendor: string;
  vendor_key: string;
  conversion: Pricing['conversion'];
  input_usd?: number;
  output_usd?: number;
  cache_usd?: number;
  input_cny?: number;
  output_cny?: number;
  cache_cny?: number;
  speed_tps: number | null;
  context: string;
  good_for: string[];
  avoid_for: string[];
  source_note: string;
};

export type Benchmark = {
  id: string;
  label: string;
  name: string;
  description: string;
  unit: string;
  direction: 'higher_is_better' | 'lower_is_better';
  source_note: string;
};

export type Scenario = {
  benchmark_id: string;
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  expected_retries: number;
  scores: Record<string, number>;
  costs?: Record<string, number>;
  score_note: string;
};

export type ModelSelectionData = {
  updated_at: string;
  currency: 'CNY';
  models: SelectionModel[];
  benchmarks: Benchmark[];
  scenarios: Scenario[];
};

export type CalculatedPrice = {
  input: number | null;
  output: number | null;
  cache: number | null;
  inputCurrency: string;
  mode: ConversionMode;
};

export type ChartPoint = {
  model: SelectionModel;
  score: number;
  cost: number;
  price: CalculatedPrice;
  pareto: boolean;
};

export function calculatedPrice(model: SelectionModel): CalculatedPrice {
  const conversion = model.conversion;
  if (conversion.mode === 'identity') {
    return {
      input: model.input_cny ?? null,
      output: model.output_cny ?? null,
      cache: model.cache_cny ?? null,
      inputCurrency: 'CNY',
      mode: conversion.mode,
    };
  }
  const multiplier = conversion.mode === 'exchange_rate'
    ? (conversion.exchange_rate ?? 1)
    : conversion.multiplier;
  return {
    input: model.input_usd == null ? null : model.input_usd * multiplier,
    output: model.output_usd == null ? null : model.output_usd * multiplier,
    cache: model.cache_usd == null ? null : model.cache_usd * multiplier,
    inputCurrency: 'USD',
    mode: conversion.mode,
  };
}

export function taskCost(model: SelectionModel, scenario: Scenario): number | null {
  const suppliedCost = scenario.costs?.[model.id];
  if (suppliedCost != null && Number.isFinite(suppliedCost)) return suppliedCost;
  const price = calculatedPrice(model);
  if (price.input == null || price.output == null || !Number.isFinite(price.input) || !Number.isFinite(price.output)) return null;
  const cacheRate = price.cache ?? price.input;
  const base = (
    scenario.input_tokens * price.input
    + scenario.cached_tokens * cacheRate
    + scenario.output_tokens * price.output
  ) / 1_000_000;
  return base * Math.max(1, scenario.expected_retries || 1);
}

export function paretoFrontier(points: ChartPoint[]): ChartPoint[] {
  return points
    .filter((candidate) => candidate.cost > 0 && Number.isFinite(candidate.score))
    .filter((candidate, index, all) => !all.some((other, otherIndex) => {
      if (index === otherIndex) return false;
      const noWorse = other.cost <= candidate.cost && other.score >= candidate.score;
      const strictlyBetter = other.cost < candidate.cost || other.score > candidate.score;
      return noWorse && strictlyBetter;
    }))
    .sort((a, b) => a.cost - b.cost);
}

export function formatMoney(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value === 0) return '¥0';
  const digits = value >= 100 ? 0 : value >= 10 ? 2 : value >= 1 ? 3 : 5;
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: digits })}`;
}

export function formatUnitPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: 4 })}`;
}

export function conversionLabel(model: SelectionModel): string {
  const conversion = model.conversion;
  if (conversion.mode === 'identity') return '人民币原价';
  if (conversion.mode === 'exchange_rate') return `美元 × 汇率 ${conversion.exchange_rate ?? '—'}`;
  return `美元 × ${conversion.multiplier}，直接记人民币`;
}
