import { chromium } from '@playwright/test'
const BASE='http://127.0.0.1:3000'
const b = await chromium.launch(); const ctx = await b.newContext({viewport:{width:1440,height:900}})

// --- 1 · does AgentFabric mount if given time / after auth? ---
const p = await ctx.newPage()
await p.goto(BASE+'/agent/', {waitUntil:'networkidle', timeout:60000})
for (const wait of [0, 2000, 4000]) {
  if (wait) await p.waitForTimeout(wait)
  const st = await p.evaluate(() => {
    const r = document.getElementById('root')
    return {kids: r ? r.children.length : -1, len: (r?.innerText||'').trim().length, url: location.href}
  })
  console.log(`  agentfabric @+${wait}ms  children=${st.kids} text=${st.len} url=${st.url.replace(BASE,'')}`)
}

// --- 2 · where IS the brand colour? scan every element, every colour prop ---
for (const [name, url] of [['landing','/'],['signin','/#/signin'],['console','/#/console']]) {
  const q = await ctx.newPage()
  await q.goto(BASE+url, {waitUntil:'networkidle', timeout:60000}); await q.waitForTimeout(1500)
  const found = await q.evaluate(() => {
    const want = ['rgb(208, 74, 2)','rgb(176, 62, 2)','rgb(255, 81, 0)','rgb(253, 81, 8)']
    const hits = {}
    for (const el of document.querySelectorAll('*')) {
      const s = getComputedStyle(el)
      for (const prop of ['backgroundColor','color','borderTopColor','borderLeftColor','outlineColor','fill','stroke','backgroundImage']) {
        const v = s[prop]; if (!v) continue
        for (const w of want) if (v.includes(w)) hits[w] = (hits[w]||0)+1
      }
    }
    return {hits, total: document.querySelectorAll('*').length}
  })
  console.log(`  ${name.padEnd(8)} elements=${found.total}  brand hits=${JSON.stringify(found.hits)}`)
  await q.close()
}
await b.close()
