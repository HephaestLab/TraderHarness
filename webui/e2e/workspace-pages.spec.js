import { test, expect } from '@playwright/test';

const routes=['/backtests/new','/','/agents','/live','/paper/accounts','/paper','/paper/daily','/results','/compare','/experiments','/showcase','/data','/settings'];
for(const width of [390,1366]){
  test(`all research pages retain navigation and fit a ${width}px screen`,async({page})=>{
    await page.setViewportSize({width,height:844});
    const errors=[];page.on('pageerror',error=>errors.push(error.message));
    for(const route of routes){
      await page.goto(route);
      await expect(page.locator('h1').first()).toBeInViewport();
      await page.evaluate(()=>document.fonts.ready);
      expect(await page.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth),route).toBeLessThanOrEqual(1);
      await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
    }
    expect(errors).toEqual([]);
  });
}
