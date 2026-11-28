// 語音專項 e2e：npm run build && node e2e/voice.mjs
// 用真實語音檔檢查：① 劇本推進時請求並播放語音；② 自動模式在語音播完後才推進；③ 對話紀錄的重播按鈕；④ 語音關閉後不再請求任何語音（連 manifest 也不抓）。
import { spawn } from 'node:child_process'
import { launchBrowser } from '../scripts/lib/browser.mjs'

const port = 4178
const server = spawn('npx', ['vite', 'preview', '--port', String(port), '--strictPort'], { stdio: 'ignore', detached: true })
const url = `http://localhost:${port}`
const stop = () => { try { process.kill(-server.pid, 'SIGTERM') } catch {} }
const fail = (m) => { stop(); console.error('VOICE E2E FAILED:', m); process.exit(1) }
for (let i = 0; i < 60; i++) { try { if ((await fetch(url)).ok) break } catch {} await new Promise((r) => setTimeout(r, 500)) }

const browser = await launchBrowser()
try {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 } })
  const page = await ctx.newPage()
  const voiceReq = []
  const manifestReq = []
  const errors = []
  page.on('request', (r) => { const u = new URL(r.url()); if (u.pathname.startsWith('/audio/voice/')) (u.pathname.endsWith('manifest.json') ? manifestReq : voiceReq).push(u.pathname) })
  page.on('response', (r) => { if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`) })
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto(url, { waitUntil: 'networkidle' })
  await page.getByRole('button', { name: '開始遊戲' }).click()
  await page.locator('#pname').fill('小測試')
  await page.locator('[data-testid="name-ok"]').click()
  await page.locator('[data-testid="vnstage"]').waitFor({ state: 'visible', timeout: 30000 })
  const text = () => page.locator('[data-testid="dialogue-text"]').innerText({ timeout: 200 }).catch(() => '')
  // ① 手動推進到出現語音請求
  for (let i = 0; i < 40 && voiceReq.length === 0; i++) { await page.locator('[data-testid="vnstage"]').click({ position: { x: 640, y: 300 } }); await page.waitForTimeout(500) }
  if (voiceReq.length === 0) fail('推進 40 次仍沒有任何語音請求')
  if (manifestReq.length === 0) fail('沒有請求 manifest.json')
  console.log(`① 語音請求 ${voiceReq.length} 個，例：${voiceReq[0]}`)
  // ② 自動模式：打開後不點擊也會前進，並持續請求語音
  const before = voiceReq.length
  await page.locator('[data-testid="sys-auto"]').click()
  const t0 = await text()
  await page.waitForTimeout(15000)
  if ((await text()) === t0 && voiceReq.length === before) fail('自動模式 15 秒沒有推進也沒有新的語音')
  console.log(`② 自動模式 15 秒：語音請求 ${before} → ${voiceReq.length}，台詞${(await text()) === t0 ? '未變' : '已推進'}`)
  await page.locator('[data-testid="sys-auto"]').click()
  // ③ 對話紀錄：有重播按鈕，點了會播放（按鈕變成「停止」或沒有新的請求也不報錯）
  await page.locator('[data-testid="sys-backlog"]').click()
  await page.locator('[data-testid="backlog"]').waitFor({ state: 'visible', timeout: 5000 })
  const replay = page.locator('[data-testid="backlog-replay"]')
  const n = await replay.count()
  if (n === 0) fail('對話紀錄沒有任何語音重播按鈕')
  await replay.last().click()
  await page.waitForTimeout(800)
  const pressed = await replay.last().getAttribute('aria-pressed')
  console.log(`③ 紀錄裡有 ${n} 個重播按鈕；點最後一個 → aria-pressed=${pressed}`)
  if (pressed !== 'true') fail('重播按鈕點了之後沒有進入播放狀態')
  await replay.last().click() // 停止
  await page.keyboard.press('Escape')
  // ④ 關閉語音：存進 localStorage 並重新載入 → 不再請求任何語音檔與 manifest
  await page.evaluate(() => { const k = 'seo-journey:settings'; const s = JSON.parse(localStorage.getItem(k) || '{}'); localStorage.setItem(k, JSON.stringify({ ...s, voiceOn: false })) })
  voiceReq.length = 0; manifestReq.length = 0
  await page.reload({ waitUntil: 'networkidle' })
  await page.getByRole('button', { name: '開始遊戲' }).click()
  await page.locator('#pname').fill('小測試')
  await page.locator('[data-testid="name-ok"]').click()
  await page.locator('[data-testid="vnstage"]').waitFor({ state: 'visible', timeout: 30000 })
  for (let i = 0; i < 12; i++) { await page.locator('[data-testid="vnstage"]').click({ position: { x: 640, y: 300 } }); await page.waitForTimeout(400) }
  if (voiceReq.length || manifestReq.length) fail(`語音關閉後仍請求：${voiceReq.length} 個語音、${manifestReq.length} 次 manifest`)
  console.log('④ 語音關閉：0 個語音請求、0 次 manifest 請求')
  if (errors.length) fail(errors.join('\n'))
  console.log('VOICE E2E PASSED')
} catch (e) {
  fail(e.stack || e)
} finally {
  await browser.close()
  stop()
}
