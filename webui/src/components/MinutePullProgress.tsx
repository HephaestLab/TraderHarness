import type { DataJob } from '../dataTypes';

type Source = NonNullable<DataJob['sources']>[string];
export function MinutePullProgress({ source }: { source: Source }) {
  if (!source.suppliers) return null;
  const running = source.status === 'running';
  const saved = source.saved_shards ?? 0;
  const outsideScope = source.resolved_without_rows ?? 0;
  const states: Record<string,string> = { fetching: '正在采集', cooldown: '暂停请求', ready: '可用 / 等待分片' };
  const freshRows = Object.values(source.suppliers).reduce((sum, item) => sum + item.rows, 0);
  const rate = source.elapsed_seconds && source.elapsed_seconds > 10 ? Math.round(freshRows / source.elapsed_seconds) : null;
  return <section className="minute-pull-progress" aria-label="K线采集与质量进度">
    <p><strong>{outsideScope ? '已核实' : '已保存'} {saved + outsideScope} / {source.total_shards ?? 0} 个分片</strong> · 已核验 {(source.validated_rows ?? 0).toLocaleString()} 条</p>
    {!!outsideScope && <p className="muted">实际保存 {saved} 个；另 {outsideScope} 个已由当日证券范围证明无需行情记录，未生成价格。</p>}
    <p className="muted">复用 {source.reused_shards ?? 0} 个断点 · 已合并 {source.merged_shards ?? 0} 个 · 跨源抽查 {source.crosschecked_shards ?? 0} 个</p>
    {!!source.local_complete_codes && <p className="muted">另有 {source.local_complete_codes.toLocaleString()} 只证券已在本地覆盖，已跳过下载。</p>}
    {rate != null && source.status === 'running' && <small>本轮下载并核验：约 {rate.toLocaleString()} 条 / 秒。接口波动时不预估完成时间。</small>}
    <p className="muted">{source.shard_granularity === 'stock_day' ? '每个分片是一只证券的一个交易日。' : '分片是单只证券的一段日期。'}已保存的有效分片可在停止或重启后继续使用；区间检查通过后才算补齐。</p>
    {!running && source.status !== 'completed' && <p role="alert">任务已停止，不会自动续传。已保存分片保留；修复原因后，点击“重试未完成数据”继续。</p>}
    {!!source.failed_shards && <p role="alert">{source.failed_shards} 个分片仍需处理，尚未补齐。</p>}
    <details open={Object.values(source.suppliers).some(s => s.status === 'cooldown')}>
      <summary>供应商状态与请求详情</summary>
      {Object.entries(source.suppliers).map(([name,s]) => <div className="minute-supplier" key={name}>
        <div><strong>{name}</strong><span>{running ? (states[s.status] || s.status) : '本轮已结束'}</span></div>
        <small>已完成 {s.completed_shards} 个分片 · {s.rows.toLocaleString()} 条 · 请求或质量失败 {s.error_count_scope === 'requests_and_quality' ? s.errors : Math.max(0, s.errors - (s.range_unavailable ?? 0))} 次</small>
        {(s.quality_rejections || s.empty_responses || s.range_unavailable) ? <small>质量拒收 {s.quality_rejections ?? 0} · 空响应 {s.empty_responses ?? 0} · 历史区间未覆盖 {s.range_unavailable ?? 0}</small> : null}
        {s.requests?.requests != null && <small>请求 {s.requests.requests.toLocaleString()} 次{s.requests.retries != null ? ` · 重试 ${s.requests.retries} 次` : ''}</small>}
        {s.requests?.used != null && <small>{s.requests.day || '本轮记录日'} 已记账 {s.requests.used.toLocaleString()}{s.requests.limit != null ? ` / ${s.requests.limit.toLocaleString()}` : ''} 次请求（含失败及翻页）</small>}
        {s.active_shard && <small>{running ? '正在处理' : '最后处理'} {s.active_shard.replaceAll('_',' · ')}</small>}
        {running && s.status === 'cooldown' && <p>该源暂时不可用，其他可用源继续分担。{s.cooldown_until ? `可再次尝试时间：${new Date(s.cooldown_until*1000).toLocaleString('zh-CN')}` : ''}</p>}
        {s.last_error && <details><summary>查看原因</summary><p className="minute-provider-error">{s.last_error}</p></details>}
      </div>)}
    </details>
    <small>BaoStock 全应用单连接 · 每日请求预算最多 45,000 次，低于官方 50,000 次上限。</small>
  </section>;
}
