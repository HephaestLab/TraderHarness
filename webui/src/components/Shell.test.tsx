import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { Shell } from './Shell';

vi.mock('../codex/PageBridge', () => ({ useCodexPage: () => ({siteToolsAvailable: false}) }));
vi.mock('./Execution', () => ({ExecutorNotifications: () => null}));

it.each(['/live', '/paper/accounts', '/experiments', '/compare', '/data'])('identifies %s as its own destination without a false parent', route => {
  render(<MemoryRouter initialEntries={[route]}><Shell /></MemoryRouter>);
  const nav = screen.getByRole('navigation', {name: '主导航'});
  expect(within(nav).getByRole('link', {name: '回测运行'})).toHaveAttribute('href', '/live');
  expect(within(nav).getByRole('link', {name: '模拟盘'})).toHaveAttribute('href', '/paper/accounts');
  const active = nav.querySelectorAll('[aria-current="page"]');
  expect(active).toHaveLength(1);
  expect(active[0]).toHaveAttribute('href', route);
  expect(screen.queryByRole('navigation', {name: '当前工作区'})).not.toBeInTheDocument();
});

it('makes every additional destination reachable from the mobile menu and closes on navigation', () => {
  render(<MemoryRouter><Shell /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', {name: '更多功能'}));
  const menu = screen.getByRole('dialog', {name: '全部功能'});
  fireEvent.click(within(menu).getByRole('link', {name: '数据管理'}));
  expect(screen.queryByRole('dialog', {name: '全部功能'})).not.toBeInTheDocument();
});
