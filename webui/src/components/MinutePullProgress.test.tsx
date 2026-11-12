import {cleanup,render,screen} from '@testing-library/react';
import {afterEach,expect,it} from 'vitest';
import {MinutePullProgress} from './MinutePullProgress';
afterEach(cleanup);
it.each([
  {limit: null, expected: '2026-10-15 已记账 42 次请求（含失败及翻页）'},
  {limit: undefined, expected: '2026-10-15 已记账 42 次请求（含失败及翻页）'},
  {limit: 45000, expected: '2026-10-15 已记账 42 / 45,000 次请求（含失败及翻页）'},
])('renders request accounting for limit $limit without inventing a quota', ({limit, expected}) => {
  // Exercise the actual wire boundary: providers can send null or omit limit.
  const requests = JSON.parse(JSON.stringify({day: '2026-10-15', used: 42, limit}));
  render(<MinutePullProgress source={{status:'running',phase:'fetching',supplier:'自在量化分钟',suppliers:{'自在量化分钟':{status:'ready',completed_shards:0,rows:0,seconds:1,errors:0,requests}}}}/>);
  const accounting = screen.getByText(/已记账 42/);
  expect(accounting).toHaveTextContent(expected);
  expect(accounting).not.toHaveTextContent(/undefined|null|\/\s*次请求/);
  if (limit == null) expect(accounting).not.toHaveTextContent('/');
});
it.each([
  {errors: 45258, range_unavailable: 45256},
  {errors: 2, range_unavailable: 45256, error_count_scope: 'requests_and_quality' as const},
])('separates unsupported history from actual failures for old and new snapshots', (counts) => {
  render(<MinutePullProgress source={{status:'running',phase:'fetching',supplier:'归档',suppliers:{archive:{status:'ready',completed_shards:0,rows:0,seconds:1,...counts}}}}/>);
  expect(screen.getByText(/请求或质量失败 2 次/)).toBeInTheDocument();
  expect(screen.getByText(/历史区间未覆盖 45256/)).toBeInTheDocument();
  expect(screen.queryByText(/失败 45258 次/)).not.toBeInTheDocument();
});
it('separates saved candles from securities proven outside the requested listing dates',()=>{
  render(<MinutePullProgress source={{status:'completed',phase:'done',supplier:'BaoStock',saved_shards:10,total_shards:12,resolved_without_rows:2,suppliers:{'BaoStock':{status:'ready',completed_shards:10,rows:10,seconds:1,errors:0}}}}/>);
  expect(screen.getByText('已核实 12 / 12 个分片')).toBeInTheDocument();
  expect(screen.getByText(/实际保存 10 个/)).toHaveTextContent('另 2 个已由当日证券范围证明无需行情记录');
});
it('explains stock-day checkpoints and separate quality and source outcomes',()=>{
  render(<MinutePullProgress source={{status:'running',phase:'fetching',supplier:'多源',shard_granularity:'stock_day',saved_shards:2,total_shards:3,suppliers:{'新浪':{status:'ready',completed_shards:2,rows:96,seconds:3,errors:2,quality_rejections:1,range_unavailable:1}}}}/>);
  expect(screen.getByText(/一只证券的一个交易日/)).toBeInTheDocument();
  expect(screen.getByText(/质量拒收 1/)).toBeInTheDocument();
  expect(screen.getByText(/历史区间未覆盖 1/)).toBeInTheDocument();
});
it('distinguishes saved shards from committed data and explains supplier cooldown',()=>{
  render(<MinutePullProgress source={{status:'running',phase:'fetching',supplier:'多源',saved_shards:12,total_shards:50,reused_shards:8,merged_shards:0,validated_rows:576,failed_shards:2,suppliers:{'东方财富':{status:'cooldown',completed_shards:0,rows:0,seconds:10,errors:2,last_error:'connection closed'},'BaoStock':{status:'fetching',completed_shards:4,rows:192,seconds:3,errors:0}}}}/>);
  expect(screen.getByText('已保存 12 / 50 个分片')).toBeInTheDocument();
  expect(screen.getByText(/已合并 0 个/)).toBeInTheDocument();
  expect(screen.getByText(/其他可用源继续分担/)).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('尚未补齐');
});
it('does not present a stopped task as downloading or automatically retrying',()=>{
  render(<MinutePullProgress source={{status:'failed',phase:'done',supplier:'多源',suppliers:{'BaoStock':{status:'fetching',active_shard:'000001_2026-09-21_2026-09-21',completed_shards:1,rows:48,seconds:2,errors:0},'东方财富':{status:'cooldown',completed_shards:0,rows:0,seconds:2,errors:2}}}}/>);
  expect(screen.queryByText('正在采集')).not.toBeInTheDocument();
  expect(screen.queryByText(/其他可用源继续分担/)).not.toBeInTheDocument();
  expect(screen.getByText(/不会自动续传/)).toBeInTheDocument();
  expect(screen.getByText(/最后处理/)).toBeInTheDocument();
});
