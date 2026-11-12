import { test, expect } from '@playwright/test';

// Bounded UI fixtures exercise interactions, not strategy or market acceptance.
const account={id:'ui-fixture',name:'持续观察账户',agent_id:'a',agent_name:'周期研究策略',initial_cash:1000000,cash:1000000,revision:7,status:'waiting',desired:'running',process_active:true,recovery_required:false,positions:{},trades:[],conditional_orders:{},equity_curve:[['2026-09-08',1000000]],completed_date:'2026-09-08',clock:{state:'waiting_next_day',next_start:'2026-09-10T09:00:00+08:00'},decision_provider:'codex',execution_mode:'manual',max_decision_calls_per_day:150};
async function paperFixture(page){
  await page.route('**/api/paper/accounts/ui-fixture/analysis?*',route=>route.fulfill({json:{account_id:account.id,revision:7,date:'2026-09-08',dates:['2026-09-08'],summary:'量能条件未满足，保持观察。',items:[],offset:0,total:0,next_offset:null,data_sources:[],data_scope:''}}));
  await page.route('**/api/paper/accounts',route=>route.fulfill({json:[account]}));
  await page.route('**/api/paper/accounts/ui-fixture/review?*',route=>{const url=new URL(route.request().url());const section=url.searchParams.get('section');const offset=Number(url.searchParams.get('offset')||0);const total=section==='decisions'?100000:0;return route.fulfill({json:{account_id:account.id,revision:7,section,offset,total,next_offset:offset+20<total?offset+20:null,items:Array.from({length:Math.min(20,Math.max(0,total-offset))},(_,i)=>({id:`record-${offset+i}`,index:offset+i,data:{type:'assistant',date:'2026-09-08',data:{content:`证据 ${offset+i}：量能条件未满足，保持观察。`}}}))}});});
}
test('paper workspace shows state and next window above the fold, with exact bounded evidence',async({page})=>{
  await page.setViewportSize({width:1366,height:768});await paperFixture(page);await page.goto('/paper/accounts');
  await expect(page.getByRole('heading',{name:'持续观察账户',exact:true})).toBeVisible();
  const next=page.getByRole('heading',{name:/已排程/});await expect(next).toBeInViewport();
  await expect(page.getByRole('heading',{name:'Agent 为什么这样做'})).toBeVisible();
  await expect(page.locator('.workspace-stats .positive')).toHaveCSS('color','rgb(238, 137, 144)');
  await page.getByRole('button',{name:'查看依据 →'}).click();await expect(page.locator('.evidence-inspector')).toContainText('record-99999');
  await page.getByText('预览提供给 Codex 的上下文').click();await expect(page.locator('.evidence-inspector pre')).toContainText('ui-fixture');
  await page.getByRole('button',{name:'关闭证据'}).click();
  await page.getByRole('tab',{name:'持仓',exact:true}).click();await expect(page.getByText('当前没有持仓')).toBeVisible();
  await page.getByRole('button',{name:'数据表',exact:true}).click();await expect(page.getByRole('table',{name:'账户权益数据表'})).toContainText('1,000,000');
  await expect(page.locator('html')).toHaveJSProperty('scrollWidth',1366);
});
test('mobile paper workspace prioritizes actions, keeps navigation and preferences usable',async({page})=>{
  await page.setViewportSize({width:390,height:844});await paperFixture(page);await page.goto('/paper/accounts');
  await expect(page.getByRole('heading',{name:/已排程/})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth)).toBeLessThanOrEqual(1);
  const boxes=await page.locator('.action-rail,.workspace-main').evaluateAll(nodes=>nodes.map(node=>({class:node.className,top:node.getBoundingClientRect().top})));expect(boxes.find(x=>x.class==='action-rail').top).toBeLessThan(boxes.find(x=>x.class==='workspace-main').top);
  await page.getByRole('link',{name:'设置',exact:true}).click();await expect(page.getByRole('heading',{name:'工作区与执行设置'})).toBeVisible();
  await page.getByRole('tab',{name:'显示与动画'}).click();await page.getByLabel('涨跌配色').selectOption('global');await page.reload();await expect(page.getByLabel('涨跌配色')).toHaveValue('global');
  await page.evaluate(()=>window.scrollTo(0,document.body.scrollHeight));
  await page.getByRole('button',{name:'更多功能'}).click();await page.getByRole('dialog',{name:'全部功能'}).getByRole('link',{name:'数据管理',exact:true}).click();await expect(page.getByRole('heading',{name:'数据管理'})).toBeVisible();
  await expect(page.getByRole('heading',{name:'数据管理'})).toBeInViewport();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth)).toBeLessThanOrEqual(1);
  await page.getByRole('link',{name:'模拟盘',exact:true}).click();
  await expect(page.locator('.workspace-stats .positive')).toHaveCSS('color','rgb(114, 196, 176)');
});
test('office loads code assets and respects reduced motion and off mode',async({page})=>{
  await page.emulateMedia({reducedMotion:'reduce'});await paperFixture(page);await page.goto('/paper/accounts');
  await expect(page.locator('.code-office canvas')).toHaveCount(0);await page.locator('.office-disclosure > summary').click();
  const canvas=page.locator('.code-office canvas');await expect(canvas).toHaveAttribute('data-action','idle');await canvas.scrollIntoViewIfNeeded();
  await expect(page.getByRole('button',{name:'播放办公室动画'})).toBeDisabled();
  const frame=await canvas.getAttribute('data-frame');await page.waitForTimeout(300);await expect(canvas).toHaveAttribute('data-frame',frame);
  await page.getByLabel('办公室显示方式').selectOption('off');await expect(canvas).toHaveCount(0);
  await page.reload();await page.locator('.office-disclosure > summary').click();await expect(page.getByLabel('办公室显示方式')).toHaveValue('off');
});
test('data preflight exposes missing dates without launching a backtest',async({page})=>{
  await page.route('**/api/data/preflight',route=>route.fulfill({json:{ready:false,start_date:'2026-09-01',end_date:'2026-09-03',trading_days:3,history_sessions:120,scope:'完整策略预检',checks:[{dataset:'five_minute',label:'五分钟行情',ready:false,detail:'所选区间存在缺失',missing_dates:['2026-09-02']}]}}));
  await page.goto('/data?tab=preflight');await page.getByLabel('开始日期').fill('2026-09-01');await page.getByLabel('结束日期').fill('2026-09-03');await page.getByRole('button',{name:'检查数据覆盖'}).click();await expect(page.getByText('存在阻止启动的数据缺口')).toBeVisible();await page.getByText('查看缺失日期和证券').click();await expect(page.getByText('2026-09-02',{exact:true})).toBeVisible();
});
test('paper trade disclosure shows rationale, actual fill and protection warning before raw records',async({page})=>{
  await paperFixture(page);
  await page.route('**/api/paper/accounts/ui-fixture/analysis?*',route=>route.fulfill({json:{account_id:account.id,revision:7,date:'2026-09-08',dates:['2026-09-08'],summary:'确认扩散后试仓。',offset:0,total:1,next_offset:null,data_sources:[],data_scope:'界面测试数据',items:[{id:'fixture-trade',index:0,data:{type:'tool_call',date:'2026-09-08',data:{phase:'open_window',sub_window:'open_1',name:'place_order',args:{action:'buy',stock_code:'300663',reasoning:'板块扩散得到确认',decision_card:{theme_logic:'订单增长带动收入',invalidation:'主线扩散失效'}},result:{success:true,action:'buy',price:8.3,quantity:100,warning:'保护单创建失败'}}}}]}}));
  await page.goto('/paper/accounts');
  await page.getByText(/展开本阶段决策链与查询证据/).click();
  await expect(page.getByRole('heading',{name:'买入已成交 · 300663'})).toBeVisible();
  await expect(page.getByText(/交易理由：板块扩散得到确认/)).toBeVisible();
  await expect(page.getByText('主线扩散失效',{exact:true})).toBeVisible();
  await expect(page.locator('.paper-evidence-facts').getByText('保护单创建失败',{exact:true})).toBeVisible();
  await expect(page.locator('.paper-original')).not.toHaveAttribute('open','');
});
