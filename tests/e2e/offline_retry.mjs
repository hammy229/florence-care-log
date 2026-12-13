// Run: node tests/e2e/offline_retry.mjs  (server on :8011 or pass a base URL)
import { chromium } from 'playwright';
const BASE = process.argv[2] || 'http://localhost:8011';
const b = await chromium.launch({channel:'chrome'});
const ctx = await b.newContext({viewport:{width:360,height:800},deviceScaleFactor:2,hasTouch:true,isMobile:true});
const page = await ctx.newPage();
const errs=[]; page.on('console',m=>{if(m.type()==='error'||m.type()==='warning')errs.push(m.text())}); page.on('pageerror',e=>errs.push('PE '+e.message));
await page.goto(BASE + '/'); await page.waitForTimeout(1200);
const before=(await page.evaluate(()=>fetch('/api/thread?after=0').then(r=>r.json()))).messages.length;
await page.route('**/api/messages',r=>r.abort());
await page.fill('#composer-input','sam slept badly last night'); await page.press('#composer-input','Enter');
await page.waitForSelector('.status-line.failed',{timeout:15000});
console.log(await page.locator('.status-line.failed').innerText(), '| note:', await page.locator('#conn-note').innerText());
await page.screenshot({path:'g.png'});
// reload while failed: outbox persists
await page.reload(); await page.waitForTimeout(1500);
console.log('after reload failed present:', await page.locator('.status-line.failed').count(), await page.locator('.status-line').allInnerTexts());
await page.unroute('**/api/messages');
await page.locator('.status-line.failed').click();
await page.waitForSelector('.status-line:text("Delivered")');
await page.waitForTimeout(6000);
const msgs=(await page.evaluate(()=>fetch('/api/thread?after=0').then(r=>r.json()))).messages;
const ins=msgs.filter(m=>m.direction==='in'&&m.body==='sam slept badly last night').length;
console.log('new msgs', msgs.length-before, 'copies of in-msg', ins);
// reload restore
const t1=await page.locator('#thread').innerText(); await page.reload(); await page.waitForTimeout(1500);
console.log('restored same:', t1===await page.locator('#thread').innerText(), 'scrolled bottom', await page.evaluate(()=>{const w=document.getElementById('thread-wrap');return w.scrollHeight-w.scrollTop-w.clientHeight<5}));
// text size
const fs=()=>page.evaluate(()=>getComputedStyle(document.documentElement).fontSize);
console.log(await fs()); await page.click('#text-bigger'); await page.click('#text-bigger'); console.log(await fs()); await page.reload(); console.log('persist',await fs()); await page.click('#text-smaller'); await page.click('#text-smaller'); await page.click('#text-smaller');console.log(await fs());
for (const i of [0,1,2,3,4,5]) { await page.click('#text-bigger'); }
console.log('max',await fs(),'hscroll', await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth));
await page.screenshot({path:'h.png'});
await page.evaluate(()=>localStorage.clear());await page.reload();
console.log('hscroll 360 normal', await page.evaluate(()=>[document.documentElement.scrollWidth,innerWidth, document.body.scrollWidth]));
console.log(errs);
await b.close();
