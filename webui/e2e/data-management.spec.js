import { test, expect } from '@playwright/test';

test('data selection, plan, durable job status and responsive layout',async({page})=>{
  let job;
  let received;
  const inventory={as_of:'2026-09-13',target_session:'2026-09-11',root:'isolated-browser-fixture',scope:'实际文件',datasets:[{id:'benchmark',label:'沪深 300 基准',provider:'BaoStock',can_pull:true,mode:'range',status:'stale',first_date:'2026-01-01',last_date:'2026-07-31',rows:100,bytes:1000,file_count:1,detail:'已有记录需核验'}]};
  const check={start_date:'2026-09-07',end_date:'2026-09-11',trading_days:5,codes:[],scope:'只检查指定区间',checks:[{dataset:'benchmark',label:'沪深 300 基准',ready:false,detail:'缺少 5 个交易日',missing_dates:['2026-09-07']}]};
  await page.route('**/api/data/inventory',route=>route.fulfill({json:inventory}));
  await page.route('**/api/data/check',route=>route.fulfill({json:check}));
  await page.route('**/api/data/plan',route=>route.fulfill({json:{datasets:['benchmark'],start_date:'2026-09-07',end_date:'2026-09-11',codes:[],scope:'仅基准',warnings:['已有记录保留'],check}}));
  await page.route('**/api/data/jobs',route=>{
    if(route.request().method()==='POST'){
      received=route.request().postDataJSON();job={id:'b'.repeat(32),datasets:received.datasets,start_date:received.start_date,end_date:received.end_date,codes:[],status:'running',phase:'fetching',results:{},current_dataset:'benchmark',created_at:1,updated_at:1};
      return route.fulfill({json:job});
    }
    return route.fulfill({json:job?[job]:[]});
  });
  await page.goto('/data');
  await expect(page.getByRole('heading',{name:'数据管理',exact:true})).toBeVisible();
  await page.getByLabel('选择沪深 300 基准').check();
  await page.getByLabel('拉取开始日期').fill('2026-09-07');
  await page.getByLabel('拉取结束日期').fill('2026-09-11');
  await page.getByRole('button',{name:'检查所选区间'}).click();
  await expect(page.getByText('缺少 5 个交易日')).toBeVisible();
  await page.getByRole('button',{name:'准备拉取'}).click();
  await page.getByRole('button',{name:'确认拉取'}).click();
  await expect(page.getByText('沪深 300 基准 · 从数据源拉取')).toBeVisible();
  expect(received.datasets).toEqual(['benchmark']);
  expect(received.start_date).toBe('2026-09-07');
  await page.reload();
  await expect(page.getByText('沪深 300 基准 · 从数据源拉取')).toBeVisible();
  job={...job,status:'completed',phase:'done',results:{benchmark:{status:'completed',rows_received:5,rows_added:5,detail:'实际数据已去重合并'}}};
  await expect(page.getByText('拉取完成',{exact:true})).toBeVisible({timeout:10000});
  await page.getByText('查看各类数据的处理结果').click();
  await expect(page.getByText('实际数据已去重合并')).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:/检查 \/ 补齐所选/}).click();
  await expect(page.getByRole('heading',{name:'检查与补齐',exact:true})).toBeInViewport();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)).toBeLessThanOrEqual(1);
});

test('minute shards distinguish saved data, canonical merges and unavailable suppliers', async ({page}) => {
  const source = {
    status:'running', phase:'fetching', supplier:'多源', unit:'shards',
    completed_units:3,total_units:10,saved_shards:3,total_shards:10,reused_shards:1,
    validated_rows:480, merged_shards:0,crosschecked_shards:0,elapsed_seconds:20,
    suppliers: {
      BaoStock:{status:'fetching',active_shard:'000001_2026-09-07_2026-09-11',completed_shards:2,rows:480,seconds:10,errors:0,requests:{used:20,limit:45000}},
      '通达信':{status:'cooldown',completed_shards:0,rows:0,seconds:0,errors:2,last_error:'连接中断',cooldown_until:Date.now()/1000+1800},
    },
  };
  const job = {id:'a'.repeat(32),datasets:['5min'],start_date:'2026-09-07',end_date:'2026-09-11',codes:[],scheduler:'supplier_parallel_v2',status:'running',phase:'fetching',results:{},current_dataset:'5min',created_at:1,updated_at:1,sources:{'5min':source}};
  await page.route('**/api/data/inventory',route=>route.fulfill({json:{datasets:[],as_of:'2026-09-16',target_session:'2026-09-15',root:'isolated-test'}}));
  await page.route('**/api/data/jobs',route=>route.fulfill({json:[job]}));
  await page.goto('/data');
  const panel = page.getByRole('region',{name:'K线采集与质量进度'});
  await expect(panel.getByText('已保存 3 / 10 个分片')).toBeVisible();
  await expect(panel.getByText(/已合并 0 个/)).toBeVisible();
  await expect(panel.getByText('暂停请求',{exact:true})).toBeVisible();
  await expect(panel.getByText(/20 \/ 45,000 次请求/)).toBeVisible();
  await panel.getByText('查看原因',{exact:true}).click();
  await expect(panel.getByText('连接中断',{exact:true})).toBeVisible();
  await panel.screenshot({path:'../outputs/audits/data-pipeline-20260916/minute-progress-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth)).toBeLessThanOrEqual(1);
  await panel.screenshot({path:'../outputs/audits/data-pipeline-20260916/minute-progress-mobile.png'});
});
