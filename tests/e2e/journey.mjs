// Run: npm i playwright && node tests/e2e/journey.mjs  (server on :8011 or pass a base URL, FLORENCE_DB scratch)
import { chromium } from 'playwright';
const BASE = process.argv[2] || 'http://localhost:8011';
const b = await chromium.launch({channel:'chrome'});
const ctx = await b.newContext({viewport:{width:390,height:844},deviceScaleFactor:2,hasTouch:true,isMobile:true});
const page = await ctx.newPage();
const errs=[]; page.on('console',m=>{if(m.type()==='error'||m.type()==='warning')errs.push(m.text())}); page.on('pageerror',e=>errs.push('PE '+e.message));
await page.goto(BASE + '/');
await page.evaluate(()=>fetch('/api/admin/seed',{method:'POST',headers:{'content-type':'application/json','X-Florence-Demo':'1'},body:'{}'}));
await page.reload(); await page.waitForTimeout(1200);
async function send(t){ await page.fill('#composer-input',t); await page.press('#composer-input','Enter'); }
async function reply(n){ await page.waitForFunction(n=>document.querySelectorAll('.msg.them').length>=n,n,{timeout:25000}); await page.waitForTimeout(600);}
const cnt=()=>page.locator('.msg.them').count();
let n=await cnt();
await send('sam had a siezure at lunch, about 2 minutes'); await reply(n+1); n=await cnt();
await send('that was a fall, not a seizure'); await reply(n+1); n=await cnt();
console.log((await page.locator('.msg.them .msg-text').last().innerText()));
await page.click('#open-log'); await page.waitForSelector('.entry');
console.log((await page.locator('#log-body').innerText()).slice(0,900));
await page.locator('.entry:has(.badge) summary').first().click();
console.log('OLD:', await page.locator('.entry:has(.badge)').first().innerText());
await page.screenshot({path:'c.png'});
await page.click('#log-dialog [data-close]');
await send('keppra 250 mg twice a day'); await reply(n+1); n=await cnt();
console.log(await page.locator('.quick-reply').allInnerTexts());
await page.screenshot({path:'d.png'});
await page.click('.quick-reply:text("yes")'); await reply(n+1); n=await cnt();
console.log(await page.locator('.msg.them .msg-text').last().innerText());
// tapback
await page.locator('.react-btn').last().click();
await page.waitForSelector('#tapback:visible'); await page.screenshot({path:'e.png'});
await page.click('#tapback button[aria-label="Love"]');
await page.waitForSelector('.reactions'); console.log('reaction shown');
// long press
const bub=page.locator('.bubble.from-florence').nth(-2); const bx=await bub.boundingBox();
await page.mouse.move(bx.x+20,bx.y+10); await page.mouse.down(); await page.waitForTimeout(700); console.log('longpress tapback visible', await page.locator('#tapback').isVisible()); await page.mouse.up();
await page.keyboard.press('Escape');
console.log(await page.evaluate(()=>fetch('/api/thread?after=0').then(r=>r.json()).then(j=>j.messages.filter(m=>m.reactions&&m.reactions.length).map(m=>[m.id,m.reactions]))));
await send('can u make me a one pager for the neuro on friday'); await reply(n+1); n=await cnt();
console.log(await page.locator('.link-card').count());
const [pop]=await Promise.all([ctx.waitForEvent('page'), page.locator('.link-card').last().click()]);
await pop.waitForLoadState(); console.log(pop.url(), (await pop.title()), (await pop.locator('body').innerText()).slice(0,300));
await pop.setViewportSize({width:390,height:844}); await pop.screenshot({path:'f.png',fullPage:false}); await pop.close();
console.log(errs);
await b.close();
