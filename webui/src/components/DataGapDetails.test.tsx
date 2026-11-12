import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { DataGapDetails } from './DataGapDetails';

afterEach(cleanup);

it('shows three gaps first and reveals the rest without opening technical records', () => {
  const gaps = Array.from({ length: 5 }, (_, index) => ({
    code: `00000${index + 1}`,
    date: '2026-09-24',
    status: 'quality_failed',
    error: `raw error ${index + 1}`,
  }));
  render(<DataGapDetails gaps={gaps} total={9} />);
  expect(screen.getByText('000003 · 2026-09-24')).toBeVisible();
  expect(screen.getByText('000004 · 2026-09-24')).not.toBeVisible();
  fireEvent.click(screen.getByText('展开其余 2 项缺口'));
  expect(screen.getByText('000004 · 2026-09-24')).toBeVisible();
  expect(screen.getByText('000005 · 2026-09-24')).toBeVisible();
  expect(screen.getByText('raw error 4')).not.toBeVisible();
  fireEvent.click(screen.getByText('展开其余 2 项缺口'));
  expect(screen.getByText('000004 · 2026-09-24')).not.toBeVisible();
  expect(screen.getByText('000003 · 2026-09-24')).toBeVisible();
});
