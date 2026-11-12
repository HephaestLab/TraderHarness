import type { DataGap } from '../dataTypes';

const reasons: Record<string, { title: string; action: string }> = {
  quality_failed: { title: '质量检查未通过', action: '价格、成交量额或完整性未通过检查，这部分数据尚未写入。需核验来源，不能当作已补齐。' },
  source_conflict: { title: '不同来源的数据冲突', action: '已保留现有数据并隔离冲突分片；先核验来源，再决定采用哪一份。' },
  provider_unavailable: { title: '供应商暂不可用', action: '供应商不可用或正在冷却。稍后重试未完成数据，已保存的有效断点可继续复用。' },
  provider_error: { title: '供应商请求失败', action: '本次请求未成功。等待连接或供应商恢复后再重试；失败不等于该证券当日没有交易。' },
  range_unavailable: { title: '本次未覆盖该历史区间', action: '该日期不在本次接口返回窗口内，盲目重试不会扩大历史范围。可缩小到可获取的区间，或导入已有的合法历史文件。' },
  empty_response: { title: '接口返回空数据', action: '无法据此确认停牌或无成交，仍按缺口处理。稍后核验供应商或证券覆盖。' },
};

export function DataGapDetails({ gaps, total }: { gaps?: DataGap[]; total?: number }) {
  if (!gaps?.length) return null;
  const count = Math.max(total ?? 0, gaps.length);
  const items = gaps.map((gap, index) => {
      const reason = reasons[gap.status ?? ''] ?? { title: '数据缺口需核验', action: '该证券区间尚未确认完整。展开技术记录查看原因，核验后再重试。' };
      const start = gap.start || gap.date;
      const range = gap.end && gap.end !== start ? `${start ?? '起始日期待核验'} — ${gap.end}` : start || '日期待核验';
      return <article key={`${gap.code}-${start}-${index}`}>
        <header><strong>{gap.code} · {range}</strong><span className="data-state incomplete">{reason.title}</span></header>
        <p>{reason.action}</p>
        <details><summary>技术记录</summary>
          {gap.error && <p className="minute-provider-error">{gap.error}</p>}
          {gap.attempts?.map((attempt, i) => <p key={i} className="minute-provider-error"><b>{attempt.source || '来源未记录'}</b> · {reasons[attempt.status ?? '']?.title || '请求记录'}{attempt.error ? `：${attempt.error}` : ''}</p>)}
        </details>
      </article>;
    });
  return <section className="data-gap-details" aria-label="未补齐数据及处理建议">
    <p><strong>未补齐明细</strong><small>{gaps.length > 3 ? '先展示' : '展示'} {Math.min(3, gaps.length)} 项，共 {count} 项</small></p>
    {items.slice(0, 3)}
    {items.length > 3 && <details>
      <summary>展开其余 {items.length - 3} 项缺口</summary>
      {items.slice(3)}
    </details>}
  </section>;
}
