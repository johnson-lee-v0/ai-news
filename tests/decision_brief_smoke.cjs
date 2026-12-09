/* Build _site first. Real browser, loopback and synthetic review-state variants. */
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(__dirname,'../_site'),manifest=JSON.parse(fs.readFileSync(path.join(root,'build.json')));
const source=JSON.parse(fs.readFileSync(path.join(root,'data/dashboard.json')));
const rows=source.articles.filter(a=>a.relevance==='material'&&a.reading_review);
const fallbackRows=[rows.at(-1),rows[0]];
const fixture=source.decision_brief?.status==='selected'?source.decision_brief:{
  status:'selected',reviewed_at:source.publication.reviewed_at,picks:fallbackRows.map(a=>({
    article_id:a.id,evidence_hash:a.reading_review.content_hash,what_changed:'A synthetic delivery milestone was reported.',
    why_it_matters:'The milestone changes the chance that the contract starts generating cash.',
    watch_next:'Check whether the milestone converts into accepted delivery and payment.'
  }))
};
const prefix='/ai-news/';
const clock=new Date(new Date(source.publication.reviewed_at).valueOf()+60*60*1000);
const types={'.js':'application/javascript','.html':'text/html','.css':'text/css','.json':'application/json','.svg':'image/svg+xml'};
async function main(){
  const server=http.createServer((req,res)=>{
    const route=new URL(req.url,'http://localhost').pathname;
    let name=route.slice(prefix.length)||'index.html';
    if(!route.startsWith(prefix)||(!(name in manifest.files)&&name!=='build.json')){res.writeHead(404);res.end();return;}
    res.setHeader('Content-Type',types[path.extname(name)]||'text/plain');
    res.end(fs.readFileSync(path.join(root,name)));
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const base=`http://127.0.0.1:${server.address().port}${prefix}`;
  let browser;
  try{
    browser=await chromium.launch({headless:true});
    for(const width of [320,390,1440]){
      const context=await browser.newContext({viewport:{width,height:844},reducedMotion:'reduce'});
      const page=await context.newPage(),bad=[],errs=[];
      page.on('pageerror',e=>errs.push(e.message));
      let shape='selected';
      await page.route('**/*',r=>{
        const url=r.request().url();
        if(!url.startsWith(base)){bad.push(url);return r.abort();}
        if(!url.endsWith('/data/dashboard.json'))return r.continue();
        const data=structuredClone(source);
        data.decision_brief=shape==='selected'?fixture:shape==='quiet'?{...fixture,status:'quiet',picks:[]}:shape==='stale-bind'?{...fixture,picks:[{...fixture.picks[0],evidence_hash:'bad'}]}:null;
        return r.fulfill({contentType:'application/json',body:JSON.stringify(data)});
      });
      await page.clock.install({time:clock});
      const ready=()=>page.locator('#panel-brief').waitFor({state:'visible'});
      await page.goto(base+'#brief');await ready();
      assert.deepEqual(await page.locator('[data-decision-id]').evaluateAll(a=>a.map(x=>x.dataset.decisionId)),fixture.picks.map(x=>x.article_id));
      const lead=page.locator('.decision-lead');
      const why=lead.locator('.decision-questions dd').nth(1);
      await why.waitFor();
      assert.match(await why.textContent(),new RegExp(fixture.picks[0].why_it_matters.replace(/[.*+?^$${}()|[\]\\]/g,'\\$&')));
      const whyBox=await why.boundingBox();
      assert(whyBox.y+whyBox.height < 750, 'The lead and its why must fit in the first viewport with space to spare');
      assert((await page.locator('#news-search').boundingBox()).y>whyBox.y+whyBox.height,'No filters before the decision');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      assert.equal(await lead.locator('.decision-provenance a').count(),1);
      assert.equal(await lead.locator('.decision-provenance time').count(),1);
      assert.equal(await lead.locator('details[open]').count(),0);
      await lead.locator('summary').click();assert.equal(await lead.locator('details[open]').count(),1);
      await lead.locator('summary').click();
      if(fixture.picks.length>1){
        const next=page.locator('details.decision-next').first();assert.equal(await next.getAttribute('open'),null);
        await next.locator(':scope > summary').focus();await page.keyboard.press('Enter');
        assert((await next.locator('article').innerText()).includes(fixture.picks[1].watch_next));
        await page.keyboard.press('Enter');
      }
      if(process.env.DECISION_QA_DIR){
        fs.mkdirSync(process.env.DECISION_QA_DIR,{recursive:true});
        await page.evaluate(()=>window.scrollTo(0,0));
        await page.screenshot({path:path.join(process.env.DECISION_QA_DIR,`brief-${width}.png`)});
      }
      await page.getByRole('button',{name:'Browse discovery'}).focus();await page.keyboard.press('Enter');
      assert.equal(await page.evaluate(()=>document.activeElement.id),'market-discovery-heading');
      await page.locator('#brief-feed article').first().waitFor();
      await page.locator('.primary-nav [data-nav="sports"]').click();await page.locator('#panel-sports').waitFor();
      await page.locator('.primary-nav [data-nav="brief"]').click();await ready();
      // Advancing the clock may trigger the regular manifest check; delayed data cannot be auto-ranked.
      await page.clock.setSystemTime(new Date(clock.valueOf()+3*86400000));
      await page.reload();await ready();assert.match(await page.locator('#decision-status').innerText(),/Last reviewed/);
      assert.match(await page.locator('.decision-rank').first().innerText(),/Lead from last review/i);
      for(const [state,expected] of [['quiet','No material change found'],['absent','No ranked briefing'],['stale-bind','No ranked briefing']]){
        shape=state;await page.reload();await ready();assert.match(await page.locator('#decision-stack').innerText(),new RegExp(expected));
        assert.equal(await page.locator('[data-decision-id]').count(),0);
      }
      assert.deepEqual(bad,[]);assert.deepEqual(errs,[]);
      console.log(JSON.stringify({width,leadBottom:Math.round(whyBox.y+whyBox.height),orderedPicks:fixture.picks.length,staleAndQuietAndUncurated:true,discoveryAndSports:true,browserErrors:0}));
      await context.close();
    }
  }finally{await browser?.close();await new Promise(r=>server.close(r));}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
