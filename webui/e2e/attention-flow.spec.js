import { test, expect } from '@playwright/test';

test('task navigation has unambiguous destinations and no selected category parent', async ({page}) => {
  await page.goto('/data');
  const nav=page.getByRole('navigation',{name:'主导航'});
  for(const [label,path] of [['模拟盘','/paper/accounts'],['回测运行','/live'],['优化实验','/experiments'],['策略对比','/compare'],['数据管理','/data']]) {
    await nav.getByRole('link',{name:label,exact:true}).click();
    await expect(page).toHaveURL(new RegExp(`${path.replace('/','\\/')}([?].*)?$`));
    await expect(nav.locator('[aria-current="page"]')).toHaveCount(1);
    await expect(nav.locator('[aria-current="page"]')).toHaveAttribute('href',path);
  }
  await expect(page.getByRole('navigation',{name:'当前工作区'})).toHaveCount(0);
});

test('data check starts with one task, reveals source detail and carries verified inputs to setup', async ({page}) => {
  await page.route('**/api/data/preflight',route=>route.fulfill({json:{ready:true,start_date:'2024-03-14',end_date:'2024-03-15',trading_days:2,history_sessions:120,checks:[{dataset:'daily',label:'日线行情',ready:true,detail:'测试检查已通过'}],scope:'测试区间'}}));
  await page.goto('/data?tab=preflight');
  await expect(page.locator('.data-source-details')).not.toHaveAttribute('open','');
  await page.locator('.data-source-details > summary').click();
  await expect(page.locator('.data-inventory')).toBeVisible();
  await page.getByLabel('开始日期').fill('2024-03-14');
  await page.getByLabel('结束日期').fill('2024-03-15');
  await expect(page.getByLabel('策略版本')).not.toHaveValue('');
  const agent=await page.getByLabel('策略版本').inputValue();
  await page.getByRole('button',{name:'检查数据覆盖'}).click();
  await expect(page.getByText('所选区间检查通过')).toBeVisible();
  await page.getByRole('link',{name:'用此区间配置回测 →'}).click();
  await expect(page.getByRole('heading',{name:'新建回测'})).toBeVisible();
  await expect(page.getByLabel('开始日期')).toHaveValue('2024-03-14');
  await expect(page.getByLabel('结束日期')).toHaveValue('2024-03-15');
  await expect(page.getByRole('navigation',{name:'主导航'}).locator('[aria-current="page"]')).toHaveAttribute('href','/live');
  expect(new URL(page.url()).searchParams.get('agent')).toBe(agent);
});

test('home defers the run form and mobile menu supports keyboard dismissal and navigation', async ({page}) => {
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');
  await expect(page.getByRole('link',{name:'新建回测',exact:true})).toBeVisible();
  await expect(page.locator('form')).toHaveCount(0);
  const more=page.getByRole('button',{name:'更多功能'});
  await more.click();
  await expect(page.getByRole('dialog',{name:'全部功能'})).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog',{name:'全部功能'})).toHaveCount(0);
  await expect(more).toBeFocused();
  await more.click();
  await page.getByRole('dialog',{name:'全部功能'}).getByRole('link',{name:'策略库'}).click();
  await expect(page.getByRole('heading',{name:'策略与版本'})).toBeVisible();
  await expect(page.getByRole('dialog',{name:'全部功能'})).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)).toBeLessThanOrEqual(1);
});
