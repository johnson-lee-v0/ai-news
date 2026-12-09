/* Build _site first. Uses only loopback and synthetic records; no external requests. */
'use strict';
const assert=require('node:assert/strict'),crypto=require('node:crypto'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const site=path.resolve(__dirname,'../_site');
const data=JSON.parse(fs.readFileSync(path.join(site,'data/dashboard.json'),'utf8'));
const now='2026-11-22T14:00:00Z',url='https://example.org/';
function story(id,scope,worth,stale=false){
  return {id,section:'sports',source_id:'test-source',title:id,url:url+id,summary:'Current source summary '+id,published_at:now,first_seen_at:now,updated_at:now,format:'article',topics:[],content_hash:'a'.repeat(64),analysis:{text:'TAKEAWAY '+id,key_takeaway:'TAKEAWAY '+id,rationale:'REASON '+id,worth_reading:worth,scope,reviewed_at:now,content_hash:(stale?'b':'a').repeat(64),source_urls:[url+id],confidence:'low',basis:'Synthetic smoke fixture'}};
}
async function run(){
 const browser=await chromium.launch({headless:true});
 const server=http.createServer((req,res)=>{
   const file=path.join(site,req.url==='/index.html'||req.url==='/'?'index.html':req.url);
   if(!file.startsWith(site+path.sep)||!fs.existsSync(file)){res.writeHead(404);res.end();return;}
   const type={'.html':'text/html','.js':'application/javascript','.json':'application/json','.css':'text/css','.svg':'image/svg+xml'}[path.extname(file)];
   res.setHeader('Content-Type',type||'text/plain');res.end(fs.readFileSync(file));
 });
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port;
 try{
  for(const width of [320,390,1440]){
   const ctx=await browser.newContext({viewport:{width,height:844},reducedMotion:'reduce'}),page=await ctx.newPage(),requests=[],errors=[];
   page.on('pageerror',e=>errors.push(e.message));
   let payload=structuredClone(data);payload.personal_wall.items=[story('verified','excerpt','dig_deeper'),story('weak','metadata','dig_deeper'),story('stale','full_text','dig_deeper',true),story('skip','full_text','skip')];
   let corrupt=false,manifestCalls=0,dashboardCalls=0;let raw=JSON.stringify(payload);
   await page.route('**/*',route=>{const u=new URL(route.request().url());requests.push(u.pathname);if(u.origin!==base)return route.abort();
    if(u.pathname==='/data/dashboard.json'){dashboardCalls++;return route.fulfill({contentType:'application/json',body:raw});}
    if(u.pathname==='/build.json'){manifestCalls++;return route.fulfill({contentType:'application/json',body:JSON.stringify({files:{'data/dashboard.json':corrupt?'0'.repeat(64):crypto.createHash('sha256').update(raw).digest('hex')}})});}
    return route.continue();});
   await page.clock.install({time:new Date('2026-12-09T12:00:00Z')});
   await page.goto(base+'/#sports');await page.locator('#sports-feed h3').first().waitFor();
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
   const stale=page.locator('#sports-feed [data-wall-id="stale"]');assert.match(await stale.innerText(),/Needs re-review/);assert.doesNotMatch(await stale.innerText(),/TAKEAWAY stale|REASON stale|dig deeper|Evidence 1/i);
   const rec=page.locator('#wall-formats-sports [data-wall-format="recommended"]');
   await rec.focus();await page.keyboard.press('Enter');assert.equal(await rec.getAttribute('aria-pressed'),'true');assert(await rec.evaluate(e=>e===document.activeElement));
   const results=page.locator('#sports-feed [data-wall-id]');assert.deepEqual(await results.evaluateAll(els=>els.map(e=>e.dataset.wallId)),['verified']);
   assert.equal(await results.first().locator('h3').evaluate(e=>e===e.parentElement.firstElementChild),true);
   await page.locator('#panel-sports [data-pulse-jump="manage-sports"]').click();assert.equal(await page.evaluate(()=>document.activeElement.id),'manage-sports');
   await page.locator('#panel-sports .pulse-manage [data-pulse-jump="sports-feed"]').click();assert.equal(await page.evaluate(()=>document.activeElement.id),'sports-feed');
   await page.clock.fastForward(601000);await page.waitForFunction(()=>document.querySelector('#publication-banner b')!==null);await page.waitForTimeout(100);assert.equal(manifestCalls,1);assert.equal(dashboardCalls,1);
   await page.locator('#sports-search').focus();
   payload.publication.commit='e'.repeat(40);raw=JSON.stringify(payload);
   await page.clock.fastForward(601000);await page.waitForTimeout(300);assert.equal(await page.locator('#edition-change').isVisible(),false,'Code-only deploy must not announce fresh news');assert.equal(dashboardCalls,2);
   payload.personal_wall.items.push(story('new-edition','full_text','dig_deeper'));raw=JSON.stringify(payload);
   await page.clock.fastForward(601000);await page.locator('#apply-edition:visible').waitFor();
   assert(!await page.locator('#sports-feed [data-wall-id="new-edition"]').count());await page.locator('#apply-edition').click();await page.locator('#sports-feed [data-wall-id="new-edition"]').waitFor();
   corrupt=true;await page.clock.fastForward(601000);await page.getByText('Could not verify a newer edition.',{exact:false}).waitFor();assert(await page.locator('#sports-feed [data-wall-id="new-edition"]').count());
   assert(!requests.some(x=>x.startsWith('/api/')));assert.deepEqual(errors,[]);await ctx.close();console.log('PASS '+width+'px: reviewed recommendations, stale suppression, focus/jumps, no overflow, new/unchanged/mismatched editions.');
  }
 }finally{await browser.close();await new Promise(r=>server.close(r));}
}
run().catch(err=>{console.error(err);process.exitCode=1;});
