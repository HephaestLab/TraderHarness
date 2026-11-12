import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { EquityChart } from './EquityChart';
import { ActionRail, Workspace } from './Workspace';
import { setWorkspacePreferences } from '../workspacePreferences';
beforeEach(()=>setWorkspacePreferences({layout:'monitor'}));
it('locks chart dates with keyboard and exposes the same values as a table',()=>{
  const select=vi.fn();render(<EquityChart series={[{label:'账户',color:'#85d5bc',values:[['2026-09-01',1000],['2026-09-02',990],['2026-09-03',1010]]}]} onDateSelect={select}/>);
  fireEvent.keyDown(screen.getByRole('img',{name:'账户权益曲线'}),{key:'ArrowLeft'});expect(select).toHaveBeenLastCalledWith('2026-09-02');
  fireEvent.click(screen.getByRole('button',{name:'数据表'}));const table=screen.getByRole('table',{name:'账户权益数据表'});expect(within(table).getByText('990')).toBeVisible();
  fireEvent.click(within(table).getByRole('button',{name:'2026/09/01'}));expect(select).toHaveBeenLastCalledWith('2026-09-01');
});
it('preserves focus layout choice across mounting and lets the user restore evidence',()=>{
  const rail=<ActionRail name="研究策略" current={{title:'等待',detail:'等待工具返回'}} next={{title:'未排程',detail:'尚未声明'}}/>;
  const view=render(<Workspace rail={rail}><p>图表区域</p></Workspace>);fireEvent.click(screen.getByRole('button',{name:'专注图表'}));expect(document.querySelector('.research-workspace')).toHaveClass('focus');view.unmount();
  render(<Workspace rail={rail}><p>图表区域</p></Workspace>);expect(screen.getByRole('button',{name:'显示行动栏'})).toHaveAttribute('aria-pressed','true');fireEvent.click(screen.getByRole('button',{name:'显示行动栏'}));expect(document.querySelector('.research-workspace')).toHaveClass('monitor');
});
