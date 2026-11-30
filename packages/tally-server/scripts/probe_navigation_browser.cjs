const fs = require('fs');
const { execFileSync } = require('child_process');
const assert = require('assert');
const url = process.argv[2];
const output = process.argv[3];
const source = execFileSync('git', ['rev-parse', 'HEAD'], {encoding:'utf8'}).trim();
const socket = new WebSocket(url);
let next = 0;
const pending = new Map();
socket.onmessage = ({data}) => {
  const message = JSON.parse(data);
  if (message.id && pending.has(message.id)) {
    const {resolve,reject,timer} = pending.get(message.id);
    pending.delete(message.id); clearTimeout(timer);
    if (message.error) reject(new Error(JSON.stringify(message.error))); else resolve(message.result);
  }
};
function send(method, params={}, sessionId) {
  return new Promise((resolve,reject)=>{
    const id = ++next;
    const timer = setTimeout(()=>reject(new Error('timeout '+method)),15000);
    pending.set(id,{resolve,reject,timer});
    socket.send(JSON.stringify({id,method,params,...(sessionId?{sessionId}:{})}));
  });
}
const pause = ms => new Promise(resolve=>setTimeout(resolve,ms));
(async()=>{
  await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject;});
  const {targetId} = await send('Target.createTarget',{url:'about:blank'});
  const {sessionId} = await send('Target.attachToTarget',{targetId,flatten:true});
  const cdp = (method,params)=>send(method,params,sessionId);
  await cdp('Page.enable'); await cdp('Runtime.enable'); await cdp('Network.enable');
  await cdp('Network.setCookie',{name:'tally_token',value:'synthetic-benchmark',url:'http://127.0.0.1:8437/'});
  async function evaluate(expression) {
    const result = await cdp('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if(result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  }
  async function ready(path, previousOrigin) {
    const start=Date.now();
    while(Date.now()-start<15000) {
      try { if(await evaluate(`location.pathname === ${JSON.stringify(path)} && document.readyState === 'complete' && performance.timeOrigin !== ${JSON.stringify(previousOrigin ?? null)}`)) return; } catch(e) {}
      await pause(50);
    }
    throw new Error('page not ready '+path);
  }
  async function goto(path) { const previous = await evaluate('performance.timeOrigin'); await cdp('Page.navigate',{url:'http://127.0.0.1:8437'+path}); await ready(path, previous); }
  async function click(selector,path) { await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`); await ready(path); }
  async function metrics() { return evaluate(`(() => { const n=performance.getEntriesByType('navigation')[0]; return {path:location.pathname,domContentLoadedMs:n.domContentLoadedEventEnd,serverTiming:n.serverTiming.map(x=>({name:x.name,duration:x.duration})),active:[...document.querySelectorAll('[aria-current=page]')].map(x=>x.textContent.trim())}; })()`); }
  const results={commit:source,checks:[],navigations:[]};
  await cdp('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await goto('/b/default/');
  for (let i=0;i<2;i++) {
    await click('.rail a[href="/b/default/balances"]','/b/default/balances'); results.navigations.push(await metrics());
    await click('a[href="/b/default/accounts/assets:three"]','/b/default/accounts/assets:three'); results.navigations.push(await metrics());
    assert((await metrics()).active.includes('Balances'));
    await click('.rail a[href="/b/default/books"]','/b/default/books'); results.navigations.push(await metrics());
    await click('.rail a[href="/b/default/"]','/b/default/'); results.navigations.push(await metrics());
  }
  results.checks.push('desktop sidebar and account detail');
  await evaluate('history.back()'); await ready('/b/default/books');
  await evaluate('history.forward()'); await ready('/b/default/');
  results.checks.push('native browser Back and Forward');
  await goto('/b/default/books');
  const small = await evaluate(`Array.from(document.querySelector('#desktop-book').options).find(o=>o.textContent.includes('Synthetic small book')).value`);
  await evaluate(`document.querySelector('#desktop-book').value=${JSON.stringify(small)};document.querySelector('#desktop-book').dispatchEvent(new Event('change',{bubbles:true}))`);
  const smallPath=new URL(small,'http://127.0.0.1:8437').pathname;
  await ready(smallPath);
  assert(await evaluate(`document.body.textContent.includes('0 transactions')`));
  results.checks.push('book switch preserves Books section and reads the small book');
  await goto('/b/default/books');
  const dirty=await evaluate(`(() => { window.confirm=()=>{window.confirmAsked=true;return false;};const input=document.querySelector('form[action$="/books/rename"] input[name="name"]') || document.querySelector('input[name="name"]');input.value='Unsaved';input.dispatchEvent(new Event('input',{bubbles:true}));const select=document.querySelector('#desktop-book');select.value=${JSON.stringify(small)};select.dispatchEvent(new Event('change',{bubbles:true}));return {asked:window.confirmAsked,path:location.pathname,value:select.value}; })()`);
  assert(dirty.asked && dirty.path==='/b/default/books' && dirty.value.includes('/b/default/'));
  results.checks.push('unsaved book form blocks a declined book switch');
  await goto('/b/default/accounts/assets:three');
  const status=await evaluate(`fetch('/v1/books/default/transactions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:'2026-09-08',description:'Fresh browser transaction',postings:[{account:'assets:three',amount:'$-2'},{account:'expenses:food',amount:'$2'}]})}).then(r=>r.status)`);
  assert.equal(status,201);
  await goto('/b/default/accounts/assets:three');
  assert(await evaluate(`document.body.textContent.includes('Fresh browser transaction')`));
  results.checks.push('a write appears on the next previously warmed account page');
  await cdp('Page.captureScreenshot',{format:'png'}).then(r=>fs.writeFileSync(output+'.desktop.png',Buffer.from(r.data,'base64')));
  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
  await click('.tabbar a[href="/b/default/balances"]','/b/default/balances');
  await click('.tabbar a[href="/b/default/books"]','/b/default/books');
  results.mobile=await metrics();
  assert(await evaluate('document.documentElement.scrollWidth <= innerWidth'));
  results.checks.push('390px bottom navigation and no horizontal overflow');
  await cdp('Page.captureScreenshot',{format:'png'}).then(r=>fs.writeFileSync(output+'.mobile.png',Buffer.from(r.data,'base64')));
  await cdp('Network.deleteCookies',{name:'tally_token',url:'http://127.0.0.1:8437/'});
  await cdp('Page.navigate',{url:'http://127.0.0.1:8437/b/default/books'}); await ready('/login');
  results.checks.push('expired authentication cannot reuse warmed private content');
  assert.equal(execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8'}).trim(),source);
  fs.writeFileSync(output,JSON.stringify(results,null,2)+'\n');
  console.log(JSON.stringify(results,null,2));
  await send('Target.closeTarget',{targetId});socket.close();
})().catch(error=>{console.error(error);socket.close();process.exitCode=1;});
