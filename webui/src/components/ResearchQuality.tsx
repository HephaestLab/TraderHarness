import { useEffect, useState } from 'react';
import { api } from '../api';
import type { BusinessCoverageState, ZeroOrderDiagnosis } from '../types';
import './ResearchQuality.css';

export function BusinessCoverage({ asOf }: { asOf?: string }) {
  const [value, setValue] = useState<BusinessCoverageState | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let cancelled = false;
    setValue(null); setError('');
    api.businessCoverage(asOf).then((data) => { if (!cancelled) setValue(data); })
      .catch(() => { if (!cancelled) setError('主营覆盖检查暂时失败，尚不能确认该时点的证据是否可用。'); });
    return () => { cancelled = true; };
  }, [asOf]);
  if (error) return <p className="research-quality" role="status">{error}</p>;
  if (!value) return <p className="execution-note" role="status">正在检查所选日期的主营证据…</p>;
  return <aside className={`research-quality ${value.status}`} aria-label="主营数据覆盖" role="status">
    <strong>{value.status === 'unavailable' ? '主营证据不可用' : value.status === 'partial' ? '主营证据不完整' : '主营证据覆盖已检查'}</strong>
    <p>{value.detail}</p>
    <small>{value.as_of} · {value.usable_stocks.toLocaleString()} 家公司有可识别主营
      {value.first_usable_date && value.first_usable_date > value.as_of ? ` · 已补采数据最早从 ${value.first_usable_date} 可用，不能倒填到此前回测` : ''}</small>
  </aside>;
}

export function ZeroOrderNotice({ value, onReview }: { value?: ZeroOrderDiagnosis | null; onReview?: () => void }) {
  if (!value) return null;
  const title = value.evidence_status === 'missing' ? '尚无成交，缺少工具记录，无法判断是否尝试下单'
    : value.order_attempts ? '已尝试下单，尚无成交'
    : value.conditional_submissions ? '已提交条件单，尚无成交' : '尚未提交下单请求';
  return <aside className="research-quality" role="status" aria-label="零成交诊断">
    <strong>{title}</strong>
    {value.evidence_status !== 'missing' && <p>{value.tool_calls} 次工具调用 · {value.order_attempts} 次下单请求，{value.rejected_orders} 次被拒绝 · {value.intraday_research_calls} 次盘中补充查询</p>}
    {value.business_unavailable > 0 && <p>{value.business_queries} 次主营查询中，{value.business_unavailable} 次没有可识别的主营分部。请先核对数据覆盖与策略要求。</p>}
    <small>零成交不代表没有机会。请结合当时的证据、弃单理由和规则核验。</small>
    {value.reported_gaps?.length ? <ul>{value.reported_gaps.map((gap, index) => <li key={index}>{gap.condition}：{({needs_query:'尚未查询',data_unavailable:'数据不可用',waiting_market:'等待行情',budget_exhausted:'查询预算已用尽',resolved:'已核验'} as Record<string,string>)[gap.status] ?? gap.status}</li>)}</ul> : null}
    {onReview && <button type="button" className="button compact" onClick={onReview}>查看决策与工具证据</button>}
  </aside>;
}
