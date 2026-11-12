import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { api } from '../api';
import { BusinessCoverage, ZeroOrderNotice } from './ResearchQuality';

vi.mock('../api', () => ({ api: { businessCoverage: vi.fn() } }));

it('distinguishes no submitted orders from missing records and rejected orders', () => {
  const { rerender } = render(<ZeroOrderNotice value={{evidence_status:'missing',order_attempts:0,rejected_orders:0,conditional_submissions:0,tool_calls:0,business_queries:0,business_unavailable:0,intraday_research_calls:0}} />);
  expect(screen.getByText(/缺少工具记录/)).toBeInTheDocument();
  rerender(<ZeroOrderNotice value={{evidence_status:'recorded_calls',order_attempts:0,rejected_orders:0,conditional_submissions:0,tool_calls:533,business_queries:36,business_unavailable:36,intraday_research_calls:1}} />);
  expect(screen.getByText('尚未提交下单请求')).toBeInTheDocument();
  expect(screen.getByText(/36 次主营查询/)).toBeInTheDocument();
  rerender(<ZeroOrderNotice value={{evidence_status:'recorded_calls',order_attempts:2,rejected_orders:2,conditional_submissions:0,tool_calls:5,business_queries:0,business_unavailable:0,intraday_research_calls:0}} />);
  expect(screen.getByText(/2 次下单请求，2 次被拒绝/)).toBeInTheDocument();
});

it('shows point-in-time coverage before starting a business-dependent strategy', async () => {
  vi.mocked(api.businessCoverage).mockResolvedValue({status:'unavailable',as_of:'2025-09-18',first_usable_date:'2026-09-08',detail:'该时点没有可用主营。',rows:20,named_rows:0,ratio_rows:0,usable_stocks:0});
  render(<BusinessCoverage asOf="2025-09-18" />);
  expect(await screen.findByText('主营证据不可用')).toBeInTheDocument();
  expect(screen.getByText(/2026-09-08/)).toBeInTheDocument();
  expect(api.businessCoverage).toHaveBeenCalledWith('2025-09-18');
});
