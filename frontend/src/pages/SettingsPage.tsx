import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, Eye, EyeOff, RefreshCw, Save, TestTube2, Trash2 } from 'lucide-react';
import Header from '../components/Header';
import { api } from '../lib/api';
import type { AppSettings, Judge, Model, Provider, ToolProtocol } from '../lib/types';
import { broadcastModelsChanged, inferToolProtocol } from '../lib/utils';

type SettingsTab = 'providers' | 'models' | 'judges';
type ModelSelection = Record<string, boolean>;

function modelKey(providerId: number | string, modelId: string) { return `${providerId}:${modelId}`; }
function shortModelName(modelId: string) { return modelId.split('/').pop() || modelId; }

export default function SettingsPage() {
  const [activeTab, setActiveTab] = useState<SettingsTab>('providers');
  const [providers, setProviders] = useState<Provider[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [judges, setJudges] = useState<Judge[]>([]);
  const [settings, setSettings] = useState<AppSettings>({ default_judge_profile_id: null });
  const [defaultJudge, setDefaultJudge] = useState('');
  const [toast, setToast] = useState('');
  const [loading, setLoading] = useState(true);
  const [visibleSecrets, setVisibleSecrets] = useState<Record<number, string>>({});
  const [editing, setEditing] = useState<Record<number, { name: string; api_base: string; api_key: string }>>({});
  const [remoteByProvider, setRemoteByProvider] = useState<Record<string, string[]>>({});
  const [pullingProvider, setPullingProvider] = useState('');
  const [selectedProviderId, setSelectedProviderId] = useState('');
  const [modelSelections, setModelSelections] = useState<ModelSelection>({});
  const [modelSearch, setModelSearch] = useState('');
  const [clearingModels, setClearingModels] = useState(false);
  const [savingModels, setSavingModels] = useState(false);
  const savingModelsRef = useRef(false);

  const [providerForm, setProviderForm] = useState({ name: '', api_base: '', api_key: '' });
  const [modelForm, setModelForm] = useState({ provider_id: '', display_name: '', model_id: '', tool_protocol: 'openai_function' as ToolProtocol });
  const [judgeForm, setJudgeForm] = useState({ provider_id: '', name: '', model_id: '' });

  const notify = (message: string) => { setToast(message); window.setTimeout(() => setToast(''), 3200); };

  const load = async () => {
    setLoading(true);
    try {
      const [nextProviders, nextModels, nextJudges, nextSettings] = await Promise.all([api('/providers'), api('/models'), api('/judges'), api('/settings')]);
      setProviders(nextProviders); setModels(nextModels); setJudges(nextJudges); setSettings(nextSettings);
      setDefaultJudge(nextSettings.default_judge_profile_id ? String(nextSettings.default_judge_profile_id) : '');
      setSelectedProviderId((current: string) => current || String(nextProviders[0]?.id || ''));
      setModelSelections((current: ModelSelection) => {
        const next = { ...current };
        nextModels.forEach((model: Model) => { const key = modelKey(model.provider_id, model.model_id); if (!(key in next)) next[key] = model.enabled; });
        return next;
      });
    } catch (error: any) { notify(`设置加载失败：${error?.message || String(error)}`); }
    finally { setLoading(false); }
  };
  useEffect(() => { load(); }, []);

  const selectedProvider = providers.find((provider) => String(provider.id) === selectedProviderId);
  const remoteModels = remoteByProvider[selectedProviderId] || [];
  const judgeRemoteModels = remoteByProvider[judgeForm.provider_id] || [];
  const existingByModelId = useMemo(() => {
    const map: Record<string, Model> = {};
    models.filter((model) => String(model.provider_id) === selectedProviderId).forEach((model) => { map[model.model_id] = model; });
    return map;
  }, [models, selectedProviderId]);
  const filteredRemoteModels = remoteModels.filter((modelId) => !modelSearch.trim() || modelId.toLowerCase().includes(modelSearch.trim().toLowerCase()));
  const selectedRemoteCount = remoteModels.filter((modelId) => modelSelections[modelKey(selectedProviderId, modelId)]).length;

  const pullModels = async (providerId = selectedProviderId) => {
    if (!providerId) { notify('请先选择供应商'); return; }
    setPullingProvider(providerId);
    try {
      const response = await api(`/providers/${providerId}/models`); const remote: string[] = response.models || [];
      setRemoteByProvider((current) => ({ ...current, [providerId]: remote }));
      setModelSelections((current) => {
        const next = { ...current };
        remote.forEach((modelId) => { const existing = models.find((model) => String(model.provider_id) === providerId && model.model_id === modelId); if (!(modelKey(providerId, modelId) in next)) next[modelKey(providerId, modelId)] = Boolean(existing?.enabled); });
        return next;
      });
      notify(response.ok ? `已拉取 ${remote.length} 个可用模型` : `拉取失败：${response.error || '供应商未返回模型'}`);
    } catch (error: any) { notify(`拉取失败：${error?.message || String(error)}`); }
    finally { setPullingProvider(''); }
  };

  const toggleAllRemote = (checked: boolean) => setModelSelections((current) => { const next = { ...current }; remoteModels.forEach((modelId) => { next[modelKey(selectedProviderId, modelId)] = checked; }); return next; });

  const saveModelSettings = async () => {
    if (!selectedProviderId || !remoteModels.length) { notify('请先拉取供应商模型'); return; }
    if (savingModelsRef.current) return;
    const selectedCount = selectedRemoteCount;
    savingModelsRef.current = true;
    setSavingModels(true);
    try {
      const response = await api('/models/sync', {
        method: 'PUT',
        body: JSON.stringify({
          provider_id: Number(selectedProviderId),
          models: remoteModels.map((modelId) => ({
            model_id: modelId,
            display_name: shortModelName(modelId),
            enabled: Boolean(modelSelections[modelKey(selectedProviderId, modelId)]),
            tool_protocol: existingByModelId[modelId]?.tool_protocol || inferToolProtocol(modelId),
          })),
        }),
      });
      await load(); broadcastModelsChanged(); notify(`模型设置已保存：新增 ${response.created || 0}，更新 ${response.updated || 0}，当前选择 ${selectedCount} 个`);
    } catch (error: any) { notify(`保存模型设置失败：${error?.message || String(error)}`); }
    finally { savingModelsRef.current = false; setSavingModels(false); }
  };

  const saveProvider = async () => { try { await api('/providers', { method: 'POST', body: JSON.stringify(providerForm) }); setProviderForm({ name: '', api_base: '', api_key: '' }); notify('供应商已保存'); await load(); } catch (error: any) { notify(`保存供应商失败：${error?.message || String(error)}`); } };
  const startEdit = (provider: Provider) => setEditing({ ...editing, [provider.id]: { name: provider.name, api_base: provider.api_base, api_key: '' } });
  const saveProviderEdit = async (provider: Provider) => { const form = editing[provider.id]; if (!form) return; const body: Record<string, string> = { name: form.name, api_base: form.api_base }; if (form.api_key) body.api_key = form.api_key; try { const next = await api(`/providers/${provider.id}`, { method: 'PATCH', body: JSON.stringify(body) }); setEditing(({ [provider.id]: _, ...rest }) => rest); setVisibleSecrets(({ [provider.id]: _, ...rest }) => rest); notify(`已更新供应商：${next.name}`); await load(); } catch (error: any) { notify(`更新供应商失败：${error?.message || String(error)}`); } };
  const revealSecret = async (provider: Provider) => { try { if (visibleSecrets[provider.id]) { setVisibleSecrets(({ [provider.id]: _, ...rest }) => rest); return; } const response = await api(`/providers/${provider.id}/secret`); setVisibleSecrets({ ...visibleSecrets, [provider.id]: response.api_key || '' }); } catch (error: any) { notify(`读取密钥失败：${error?.message || String(error)}`); } };
  const deleteProvider = async (provider: Provider) => { try { await api(`/providers/${provider.id}`, { method: 'DELETE' }); notify('供应商已删除'); await load(); broadcastModelsChanged(); } catch (error: any) { notify(`删除供应商失败：${error?.message || String(error)}`); } };
  const testProvider = async (provider: Provider) => { try { const response = await api(`/providers/${provider.id}/test`, { method: 'POST', body: JSON.stringify({ model_id: models.find((model) => model.provider_id === provider.id)?.model_id || remoteByProvider[String(provider.id)]?.[0] }) }); notify(`${provider.name}：${response.ok ? `OK ${response.latency}s` : `失败 ${response.error}`}`); } catch (error: any) { notify(`${provider.name}：测试失败 ${error?.message || String(error)}`); } };
  const saveModel = async () => { try { await api('/models', { method: 'POST', body: JSON.stringify({ ...modelForm, provider_id: Number(modelForm.provider_id || selectedProviderId), display_name: modelForm.display_name || modelForm.model_id }) }); setModelForm({ provider_id: selectedProviderId, display_name: '', model_id: '', tool_protocol: 'openai_function' }); notify('模型已保存'); await load(); broadcastModelsChanged(); } catch (error: any) { notify(`保存模型失败：${error?.message || String(error)}`); } };
  const deleteModel = async (model: Model) => { try { await api(`/models/${model.id}`, { method: 'DELETE' }); notify('模型已删除'); await load(); broadcastModelsChanged(); } catch (error: any) { notify(`删除模型失败：${error?.message || String(error)}`); } };
  const clearModels = async () => {
    if (!models.length || clearingModels) return;
    if (!window.confirm(`确定清除模型库中的全部 ${models.length} 个模型吗？这会同时删除关联的测速样本，题库与历史评测记录保留。`)) return;
    setClearingModels(true);
    try {
      const response = await api('/models/clear', { method: 'DELETE' });
      setModelSelections({});
      notify(`模型库已清除：删除 ${response.deleted || 0} 个模型`);
      await load();
      broadcastModelsChanged();
    } catch (error: any) { notify(`清除模型库失败：${error?.message || String(error)}`); }
    finally { setClearingModels(false); }
  };
  const saveJudge = async () => { try { await api('/judges', { method: 'POST', body: JSON.stringify({ ...judgeForm, provider_id: Number(judgeForm.provider_id) }) }); setJudgeForm({ provider_id: '', name: '', model_id: '' }); notify('裁判模型已保存'); await load(); } catch (error: any) { notify(`保存裁判失败：${error?.message || String(error)}`); } };
  const saveDefaultJudge = async () => { try { const next: AppSettings = await api('/settings', { method: 'PATCH', body: JSON.stringify({ default_judge_profile_id: defaultJudge ? Number(defaultJudge) : null }) }); setSettings(next); setDefaultJudge(next.default_judge_profile_id ? String(next.default_judge_profile_id) : ''); notify(next.default_judge ? '默认裁判模型已保存' : '已清空默认裁判模型'); window.dispatchEvent(new CustomEvent('settings-changed')); } catch (error: any) { notify(`保存默认裁判失败：${error?.message || String(error)}`); } };

  const tabs: Array<{ id: SettingsTab; label: string; count: number; note: string }> = [{ id: 'providers', label: '提供商', count: providers.length, note: '连接与密钥' }, { id: 'models', label: '模型', count: models.filter((model) => model.enabled).length, note: '拉取与启用' }, { id: 'judges', label: '裁判模型', count: judges.length, note: '默认评分器' }];

  return <section className="settings-page">
    <Header title="设置" sub="集中管理连接、可用模型和评分策略。每个标签只保留当前工作所需的操作。" />
    {toast && <div className="toast" role="status">{toast}</div>}
    <nav className="settings-tabs" aria-label="设置分类">{tabs.map((tab) => <button key={tab.id} className={activeTab === tab.id ? 'settings-tab active' : 'settings-tab'} onClick={() => setActiveTab(tab.id)}><span><b>{tab.label}</b><small>{tab.note}</small></span><strong>{tab.count}</strong></button>)}</nav>
    {loading && <p className="notice settings-loading">正在加载设置…</p>}

    {activeTab === 'providers' && <div className="settings-workspace"><div className="workspace-heading"><div><span className="eyebrow">连接目录</span><h2>提供商</h2><p className="muted">保存 OpenAI-compatible Endpoint 与 API Key。密钥加密保存，可按需临时显示。</p></div><span className="workspace-count">{providers.length} 个已保存</span></div><div className="provider-layout"><div className="settings-form-block"><div className="form-heading"><div><b>新增连接</b><small>添加后即可拉取模型</small></div><span className="step-mark">01</span></div><label>名称<input placeholder="例如 OpenAI / DeepSeek" value={providerForm.name} onChange={(event) => setProviderForm({ ...providerForm, name: event.target.value })} /></label><label>API Endpoint<input placeholder="https://api.openai.com/v1" value={providerForm.api_base} onChange={(event) => setProviderForm({ ...providerForm, api_base: event.target.value })} /></label><label>API Key<input type="password" placeholder="sk-..." value={providerForm.api_key} onChange={(event) => setProviderForm({ ...providerForm, api_key: event.target.value })} /></label><button className="primary-action" onClick={saveProvider}><Check size={16} />保存提供商</button></div><div className="provider-list-block"><div className="list-heading"><div><b>已保存连接</b><small>测试、编辑或移除现有连接</small></div><button className="icon-button" title="刷新设置" aria-label="刷新设置" onClick={load}><RefreshCw size={16} /></button></div>{providers.length ? <div className="provider-stack">{providers.map((provider) => { const form = editing[provider.id]; const revealed = visibleSecrets[provider.id]; return <article className="provider-card" key={provider.id}>{form ? <><div className="edit-fields"><input value={form.name} onChange={(event) => setEditing({ ...editing, [provider.id]: { ...form, name: event.target.value } })} /><input value={form.api_base} onChange={(event) => setEditing({ ...editing, [provider.id]: { ...form, api_base: event.target.value } })} /><input type="password" placeholder="新 API Key（留空不改）" value={form.api_key} onChange={(event) => setEditing({ ...editing, [provider.id]: { ...form, api_key: event.target.value } })} /></div><div className="inline"><button onClick={() => saveProviderEdit(provider)}><Save size={15} />保存修改</button><button onClick={() => setEditing(({ [provider.id]: _, ...rest }) => rest)}>取消</button></div></> : <><div className="provider-card-head"><div><b>{provider.name}</b><small>{provider.api_base}</small></div><span className={provider.enabled ? 'status-dot on' : 'status-dot'}>{provider.enabled ? '启用' : '停用'}</span></div><div className="secret-line"><span>Key</span><code>{revealed || `已保存 · ${provider.api_key_fingerprint || '无指纹'}`}</code></div><div className="inline provider-actions"><button onClick={() => revealSecret(provider)}>{revealed ? <EyeOff size={15} /> : <Eye size={15} />}{revealed ? '隐藏' : '显示'}</button><button disabled={!revealed} onClick={() => navigator.clipboard.writeText(revealed || '').then(() => notify('已复制到剪贴板'))}><Copy size={15} />复制</button><button onClick={() => startEdit(provider)}>编辑</button><button onClick={() => testProvider(provider)}><TestTube2 size={15} />测试</button><button className="danger" onClick={() => deleteProvider(provider)}><Trash2 size={15} />删除</button></div></>}</article>; })}</div> : <div className="empty-state"><span>—</span><b>还没有提供商</b><small>先在左侧保存一个 API 连接</small></div>}</div></div></div>}

    {activeTab === 'models' && <div className="settings-workspace model-workspace"><div className="workspace-heading"><div><span className="eyebrow">目录同步</span><h2>模型</h2><p className="muted">从提供商拉取完整模型目录，用名称前的勾选框决定哪些模型参与评测。</p></div><div className="workspace-heading-actions"><span className="workspace-count">{selectedRemoteCount}/{remoteModels.length || 0} 已选</span><button onClick={saveModelSettings} disabled={!remoteModels.length || savingModels} aria-busy={savingModels}><Save size={16} />{savingModels ? '保存中…' : '保存设置'}</button></div></div><div className="model-toolbar"><label className="toolbar-field">提供商<select value={selectedProviderId} onChange={(event) => { setSelectedProviderId(event.target.value); setModelSearch(''); }} disabled={savingModels}><option value="">选择供应商</option>{providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></label><button className="pull-button" onClick={() => pullModels()} disabled={!selectedProviderId || pullingProvider === selectedProviderId || savingModels}><RefreshCw size={16} className={pullingProvider === selectedProviderId ? 'spin' : ''} />{pullingProvider === selectedProviderId ? '拉取中…' : '拉取可用模型'}</button><label className="search-field">筛选<input placeholder="搜索模型名称" value={modelSearch} onChange={(event) => setModelSearch(event.target.value)} disabled={savingModels} /></label></div>{!remoteModels.length ? <div className="model-empty"><div className="empty-glyph">↗</div><b>{selectedProvider ? '还没有模型目录' : '先选择一个提供商'}</b><p>{selectedProvider ? '点击“拉取可用模型”，接口返回的全部模型会显示在这里。' : '模型目录属于具体提供商，请先选择连接。'}</p></div> : <><div className="model-table-wrap"><table className="model-table"><thead><tr><th className="check-col"><label className="check-all"><input type="checkbox" checked={Boolean(remoteModels.length && selectedRemoteCount === remoteModels.length)} onChange={(event) => toggleAllRemote(event.target.checked)} aria-label="全选模型" disabled={savingModels} /></label></th><th>模型名称</th><th>模型 ID</th><th>提供商</th><th>工具协议</th><th>本地状态</th></tr></thead><tbody>{filteredRemoteModels.map((modelId) => { const existing = existingByModelId[modelId]; const checked = Boolean(modelSelections[modelKey(selectedProviderId, modelId)]); const protocol = existing?.tool_protocol || inferToolProtocol(modelId); const isPending = existing ? existing.enabled !== checked : checked; const stateLabel = existing ? (isPending ? (checked ? '待启用' : '待停用') : (checked ? '已启用' : '已停用')) : (checked ? '待添加' : '未添加'); return <tr className={checked ? 'is-selected' : ''} key={modelId}><td className="check-col"><label className="model-check-cell"><input type="checkbox" checked={checked} onChange={(event) => setModelSelections({ ...modelSelections, [modelKey(selectedProviderId, modelId)]: event.target.checked })} aria-label={`选择 ${modelId}`} disabled={savingModels} /></label></td><td><b>{shortModelName(modelId)}</b></td><td><code className="model-id">{modelId}</code></td><td>{selectedProvider?.name || '—'}</td><td><span className="protocol-chip">{protocol === 'anthropic_tool' ? 'Anthropic' : 'OpenAI'}</span></td><td><span className={isPending ? 'state-chip pending' : checked ? 'state-chip enabled' : 'state-chip'}>{stateLabel}</span></td></tr>; })}</tbody></table>{!filteredRemoteModels.length && <div className="table-empty">没有匹配“{modelSearch}”的模型。</div>}</div><div className="model-save-bar"><div><b>{selectedRemoteCount} 个模型将参与评测</b><small>未勾选的已保存模型会被停用，新勾选模型会加入模型库。</small></div><button className="primary-action" onClick={saveModelSettings} disabled={savingModels} aria-busy={savingModels}><Save size={16} />{savingModels ? '保存中…' : '保存模型设置'}</button></div></>}<details className="manual-model"><summary>手动添加模型</summary><div className="manual-model-form"><select value={modelForm.provider_id || selectedProviderId} onChange={(event) => setModelForm({ ...modelForm, provider_id: event.target.value })} disabled={savingModels}><option value="">选择供应商</option>{providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select><input placeholder="显示名称" value={modelForm.display_name} onChange={(event) => setModelForm({ ...modelForm, display_name: event.target.value })} disabled={savingModels} /><input placeholder="model id" value={modelForm.model_id} onChange={(event) => { const modelId = event.target.value; setModelForm({ ...modelForm, model_id: modelId, tool_protocol: inferToolProtocol(modelId) }); }} disabled={savingModels} /><select value={modelForm.tool_protocol} onChange={(event) => setModelForm({ ...modelForm, tool_protocol: event.target.value as ToolProtocol })} disabled={savingModels}><option value="openai_function">OpenAI 工具协议</option><option value="anthropic_tool">Anthropic 工具协议</option></select><button onClick={saveModel} disabled={savingModels}><Save size={15} />保存模型</button></div></details><div className="saved-models"><div className="list-heading"><div><b>模型库</b><small>已保存模型可从这里移除</small></div><div className="inline saved-model-heading-actions"><span>{models.length} 个</span><button className="danger clear-models-button" onClick={clearModels} disabled={!models.length || clearingModels || savingModels}><Trash2 size={15} />{clearingModels ? '清除中…' : '一键清除'}</button></div></div><div className="saved-model-list model-library-list">{models.map((model) => <div className="saved-model-row" key={model.id}><span className={model.enabled ? 'model-state-mark enabled' : 'model-state-mark'}>{model.enabled ? <Check size={13} /> : '·'}</span><div><b>{model.display_name}</b><small>{model.provider_name || '—'} · {model.model_id}</small></div><span className="saved-model-protocol">{model.tool_protocol === 'anthropic_tool' ? 'Anthropic' : 'OpenAI'}</span><button className="icon-button danger" title={`删除 ${model.display_name}`} aria-label={`删除 ${model.display_name}`} onClick={() => deleteModel(model)} disabled={savingModels}><Trash2 size={15} /></button></div>)}</div></div></div>}

    {activeTab === 'judges' && <div className="settings-workspace"><div className="workspace-heading"><div><span className="eyebrow">评分策略</span><h2>裁判模型</h2><p className="muted">用于主观题和非确定性题打分。默认裁判会用于整轮运行，也可在运行窗口临时改选。</p></div><span className="workspace-count">{judges.length} 个已保存</span></div><div className="judge-layout"><div className="settings-form-block"><div className="form-heading"><div><b>默认裁判</b><small>运行时自动使用</small></div><span className="step-mark">01</span></div><label>默认裁判模型<select value={defaultJudge} onChange={(event) => setDefaultJudge(event.target.value)}><option value="">不设置默认裁判</option>{judges.map((judge) => <option key={judge.id} value={judge.id}>{judge.name} · {judge.model_id}</option>)}</select></label><button className="primary-action" onClick={saveDefaultJudge}><Save size={16} />保存默认裁判</button><div className="default-note">{settings.default_judge ? <><b>当前默认</b><span>{settings.default_judge.name}</span><small>{settings.default_judge.provider_name} · {settings.default_judge.model_id}</small></> : <><b>尚未设置默认裁判</b><small>运行页面会要求你临时选择</small></>}</div></div><div className="settings-form-block judge-create"><div className="form-heading"><div><b>新增裁判模型</b><small>创建可选的评分器配置</small></div><span className="step-mark">02</span></div><label>提供商<select value={judgeForm.provider_id} onChange={(event) => setJudgeForm({ ...judgeForm, provider_id: event.target.value, model_id: '' })}><option value="">选择供应商</option>{providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select></label><div className="inline judge-pull"><button onClick={() => pullModels(judgeForm.provider_id)} disabled={!judgeForm.provider_id || pullingProvider === judgeForm.provider_id}><RefreshCw size={15} className={pullingProvider === judgeForm.provider_id ? 'spin' : ''} />{pullingProvider === judgeForm.provider_id ? '拉取中…' : '拉取可用模型'}</button>{judgeRemoteModels.length > 0 && <select value={judgeForm.model_id} onChange={(event) => setJudgeForm({ ...judgeForm, model_id: event.target.value, name: judgeForm.name || shortModelName(event.target.value) })}><option value="">从目录选择模型</option>{judgeRemoteModels.map((modelId) => <option key={modelId} value={modelId}>{modelId}</option>)}</select>}</div><label>名称<input placeholder="例如 GPT-4.1 Judge" value={judgeForm.name} onChange={(event) => setJudgeForm({ ...judgeForm, name: event.target.value })} /></label><label>模型 ID<input placeholder="model id" value={judgeForm.model_id} onChange={(event) => setJudgeForm({ ...judgeForm, model_id: event.target.value })} /></label><button className="primary-action" onClick={saveJudge}><Save size={16} />保存裁判模型</button></div></div><div className="saved-models judge-list"><div className="list-heading"><div><b>裁判模型库</b><small>可在运行配置中选择</small></div><span>{judges.length} 个</span></div>{judges.length ? <div className="saved-model-list">{judges.map((judge) => <div className="saved-model-row" key={judge.id}><span className="judge-mark">J</span><div><b>{judge.name}</b><small>{judge.provider_name || '—'} · {judge.model_id}</small></div>{settings.default_judge_profile_id === judge.id && <span className="state-chip enabled">默认</span>}<button className="icon-button danger" title={`删除 ${judge.name}`} aria-label={`删除 ${judge.name}`} onClick={async () => { try { await api(`/judges/${judge.id}`, { method: 'DELETE' }); notify('裁判模型已删除'); await load(); } catch (error: any) { notify(`删除裁判失败：${error?.message || String(error)}`); } }}><Trash2 size={15} /></button></div>)}</div> : <div className="empty-state"><span>J</span><b>还没有裁判模型</b><small>创建一个评分器配置后即可使用</small></div>}</div></div>}
  </section>;
}
