import { chromium } from '@playwright/test'
const BASE='http://127.0.0.1:3000'
const b = await chromium.launch(); const ctx = await b.newContext({viewport:{width:1440,height:900}})
const p = await ctx.newPage()
const errs=[]; p.on('console',m=>{if(m.type()==='error')errs.push(m.text().slice(0,120))})
const r = await p.goto(BASE+'/agent/', {waitUntil:'load', timeout:120000}).catch(e=>e)
console.log('  navigation:', r instanceof Error ? 'ERROR '+r.message.slice(0,70) : r.status())
await p.waitForTimeout(6000)                      // let redirects settle
await p.waitForLoadState('networkidle').catch(()=>{})
const st = await p.evaluate(()=>{const r=document.getElementById('root');
  return{k:r?r.children.length:-1,t:(r?.innerText||'').replace(/\s+/g,' ').trim().slice(0,90),u:location.pathname+location.hash}}).catch(e=>({err:String(e).slice(0,60)}))
console.log('  settled:', JSON.stringify(st))
console.log('  console errors:', errs.length ? errs.slice(0,2) : 'none')
await p.screenshot({path:'ui-shots/06-agentfabric-signedout.png', fullPage:true}).catch(()=>{})
await b.close()
