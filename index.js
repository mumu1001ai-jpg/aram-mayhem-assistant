import { spawn } from 'node:child_process'
import { closeSync, existsSync, mkdirSync, openSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * Host half of the ARAM: Mayhem DSH plugin.
 *
 * It owns the local Python service and exposes its operations as agent tools.
 * The client page (client.js) talks to the same service over loopback.
 */
export const name = 'aram-mayhem'
export const inject = ['tools', 'systemPrompt', 'webServer', 'connection']

const DEFAULTS = {
  pythonPath: 'python',
  host: '127.0.0.1',
  port: 8123,
}

const here = dirname(fileURLToPath(import.meta.url))
const serviceScript = join(here, 'scripts', 'dsh_service.py')
const serviceLog = join(here, 'logs', 'dsh-service.log')

function readServiceLogTail(maxLines = 14) {
  try {
    const text = readFileSync(serviceLog, 'utf8').trimEnd()
    if (!text) return ''
    return text.split(/\r?\n/).slice(-maxLines).join('\n')
  } catch {
    return ''
  }
}

function serviceFailure(prefix) {
  const tail = readServiceLogTail()
  return tail ? `${prefix}\n\n最近日志：\n${tail}` : `${prefix}\n\n日志文件：${serviceLog}`
}

/** @param {unknown} value */
const asText = value => [{ type: 'text', text: String(value) }]

/** @param {Record<string, unknown>} properties @param {string[]} required */
const objectSchema = (properties, required = []) => ({
  type: 'object',
  properties,
  ...(required.length ? { required } : {}),
})

function fmtPct(value) {
  return typeof value === 'number' ? `${(value * 100).toFixed(1)}%` : '--'
}

function fmtEval(item) {
  const a = item.augment || {}
  const tags = (item.tags || []).filter(Boolean)
  return `${a.name}（${a.rarity_label || a.rarity || '?'}，${item.tier}）`
    + ` ${Number(item.score || 0).toFixed(0)} 分`
    + `｜胜率 ${item.win_rate_label || fmtPct(item.adjusted_win_rate)}`
    + `｜差值 ${item.delta_label || '0.0'}pp`
    + `｜选取 ${item.pick_rate_label || '--'}`
    + `｜样本 ${Number(item.games || 0).toLocaleString('en-US')}`
    + (tags.length ? `｜${tags.join(' / ')}` : '')
}

function fmtChampion(summary) {
  const c = summary.champion
  const lines = [
    `${c.name}（${c.title}）${c.tier}｜胜率 ${c.win_rate_label}｜排名 ${c.rank}｜选取 ${c.pick_rate_label}｜样本 ${Number(c.games || 0).toLocaleString('en-US')}`,
    `推荐取向：${summary.style_label || '均衡强化'}`,
  ]
  if (summary.top_augments?.length) {
    lines.push('', '推荐海克斯：')
    summary.top_augments.forEach((item, index) => lines.push(`${index + 1}. ${fmtEval(item)}`))
  }
  if (summary.build) {
    lines.push('', buildBrief(summary.build))
    if (summary.build.notes) lines.push(summary.build.notes)
  }
  return lines.join('\n')
}

function buildBrief(build) {
  const names = items => (items || []).map(item => item.name).join(' + ') || '暂无'
  const cores = (build.core_builds || []).map((core, index) =>
    `${index + 1}) ${(core.items || []).map(item => item.name).join(' → ')}（${core.win_rate_label}，${Number(core.games || 0).toLocaleString('en-US')} 局）`,
  )
  const destiny = build.destiny
    ? `${(build.destiny.items || []).map(item => item.name).join(' / ')}（${build.destiny.win_rate_label}，${Number(build.destiny.games || 0).toLocaleString('en-US')} 局）`
    : '暂无达标样本'
  return [
    `出门装：${names(build.starting_items)}`,
    `核心：${cores.join('；') || '暂无'}`,
    `鞋子：${names(build.boots)}`,
    `召唤师技能：${(build.spells || []).join(' + ') || '暂无'}`,
    `技能加点：${(build.skill_priority || []).join(' → ') || '暂无'}（${build.skill_note || '通用模板'}）`,
    `命运之武器：${destiny}`,
  ].join('\n')
}

function fmtLiveTeam(label, team) {
  const players = team?.players || []
  const hidden = Number(team?.hidden_count || 0)
  if (!players.length) {
    return `${label}：${hidden > 0 ? `客户端未公开（${hidden} 位）` : '暂无数据'}`
  }
  const lines = [`${label}（${players.length} 位${hidden > 0 ? `，未公开 ${hidden} 位` : ''}）：`]
  for (const p of players) {
    const items = (p.items || []).filter(i => !i.consumable).map(i => i.name).join(' + ') || '无装备'
    const spells = (p.summoner_spells || []).join('/')
    const selfTag = p.is_self ? ' [我]' : ''
    lines.push(
      `- ${p.champion_name}${selfTag} Lv.${p.level} ${p.kda_label}`
      + (spells ? `｜${spells}` : '')
      + `｜${items}`,
    )
  }
  return lines.join('\n')
}

function fmtLiveRecommendation(rec) {
  if (!rec) return '当前无法生成对局出装推荐（尚未识别到英雄）。'
  const roleSuffix = rec.detected_role_label ? `｜${rec.detected_role_label}` : ''
  const lines = [
    `${rec.champion_name} · 对局出装建议（${rec.recommended_route_label || rec.detected_style_label || '常规'}${roleSuffix}）`,
  ]
  if (rec.route_reason) lines.push(`路线：${rec.route_reason}`)
  if (rec.last_death?.available && rec.last_death.recommended_focus) {
    lines.push(`上次阵亡：${rec.last_death.recommended_focus}`)
  }
  if (rec.context?.threat_pattern_label) {
    lines.push(`策略：${rec.context.threat_pattern_label}${rec.context.strategy_advice ? ` — ${rec.context.strategy_advice}` : ''}`)
  }
  if (rec.context?.threat_badges?.length) {
    lines.push(`局势：${rec.context.threat_badges.join(' · ')}`)
  }
  if (rec.current_gold > 0) {
    lines.push(`当前金币：${Math.floor(rec.current_gold)}G`)
  }
  if (rec.quick_components?.length) {
    lines.push('', '优先过渡小件：')
    for (const item of rec.quick_components) {
      lines.push(`- ${item.name}（${item.price}G${item.affordable ? ' · 当前可买' : ''}）：${(item.reasons || []).join('；')}`)
    }
  }
  if (rec.boots?.length && !rec.boots_owned) {
    lines.push('', '鞋子建议：')
    for (const boot of rec.boots) {
      lines.push(`- ${boot.name}（${boot.price}G${boot.affordable ? ' · 可买' : ''}）：${(boot.reasons || []).join('；')}`)
    }
  }
  if (rec.next_items?.length) {
    lines.push('', '下一步推荐成装：')
    rec.next_items.forEach((item, index) => {
      lines.push(
        `${index + 1}. [${item.role}] ${item.name}（${item.price}G${item.affordable ? ' · 当前可买' : ''} · ${Math.round(item.score)}分）`
        + `：${(item.reasons || []).join('；')}`,
      )
    })
  }
  if (rec.alerts?.length) {
    lines.push('', '局势与避坑提醒：')
    for (const alert of rec.alerts) {
      lines.push(`- ${alert.title}：${alert.detail}`)
    }
  }
  if (rec.note) lines.push('', rec.note)
  return lines.join('\n')
}

/**
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {Partial<typeof DEFAULTS>} [config]
 */
export function apply(ctx, config = {}) {
  const cfg = { ...DEFAULTS, ...config }
  const base = `http://${cfg.host}:${cfg.port}`
  let child = null
  let starting = null
  let metaCache = null
  let metaAt = 0

  async function alive() {
    try {
      const response = await fetch(`${base}/health`, { signal: AbortSignal.timeout(1200) })
      if (!response.ok) return false
      const data = await response.json().catch(() => null)
      return data?.service === 'aram-mayhem-dsh'
    } catch {
      return false
    }
  }

  async function serviceInfo() {
    try {
      const response = await fetch(`${base}/health`, { signal: AbortSignal.timeout(1200) })
      if (!response.ok) return { ok: true, running: false, starting: !!starting }
      const data = await response.json().catch(() => null)
      if (data?.service !== 'aram-mayhem-dsh') return { ok: true, running: false, starting: !!starting }
      return { ok: true, running: true, pid: data.pid, version: data.version, starting: false }
    } catch {
      return { ok: true, running: false, starting: !!starting }
    }
  }

  async function startService() {
    const current = await serviceInfo()
    if (current.running) return current
    if (starting) {
      try { await starting } catch { /* propagate below via status */ }
      return serviceInfo()
    }
    starting = (async () => {
      if (!existsSync(serviceScript)) throw new Error(`本地服务脚本不存在：${serviceScript}`)
      if (!child) {
        let logFd = null
        try {
          mkdirSync(dirname(serviceLog), { recursive: true })
          logFd = openSync(serviceLog, 'a')
        } catch { /* logging is best-effort */ }
        let spawnError = null
        child = spawn(cfg.pythonPath, [serviceScript, '--port', String(cfg.port), '--root', here], {
          cwd: here,
          detached: true,
          stdio: ['ignore', logFd ?? 'ignore', logFd ?? 'ignore'],
          windowsHide: true,
        })
        if (logFd !== null) closeSync(logFd)
        child.once('error', error => { spawnError = error })
        child.on('error', () => { child = null })
        child.on('exit', () => { child = null })
        child._aramSpawnError = () => spawnError
        child.unref()
      }
      const deadline = Date.now() + 60_000
      while (Date.now() < deadline) {
        const spawnError = child?._aramSpawnError?.()
        if (spawnError) {
          throw new Error(`无法启动 Python（${cfg.pythonPath}）：${spawnError.message}`)
        }
        await new Promise(resolve => setTimeout(resolve, 700))
        if (await alive()) return
        if (!child) {
          throw new Error(
            serviceFailure(`Python 服务进程已退出（${cfg.pythonPath}）。常见原因是依赖缺失、端口 8123 被占用或 Python 版本不兼容。`),
          )
        }
      }
      throw new Error(
        serviceFailure(
          `海斗助手服务启动超时（${base}）。请确认 ${cfg.pythonPath} 可用并安装依赖：`
          + `python -m pip install -r "${join(here, 'requirements-dsh.txt')}"`,
        ),
      )
    })()
    try {
      await starting
    } finally {
      starting = null
    }
    // A fresh service start is an explicit user action; show the icon as well.
    // The icon remains independently switchable, and stopService closes it.
    try {
      await fetch(`${base}/overlay/start`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ persist: true }),
        signal: AbortSignal.timeout(12_000),
      })
    } catch { /* service is still usable without PySide6/icon */ }
    return serviceInfo()
  }

  async function stopService() {
    if (starting) {
      try { await starting } catch { /* start failed */ }
    }
    // The icon is a separate process; close it before stopping its API.
    try {
      await fetch(`${base}/overlay/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
        signal: AbortSignal.timeout(1500),
      })
    } catch { /* service or icon not running */ }
    const current = await serviceInfo()
    if (!current.running) {
      child = null
      return current
    }
    const pid = child?.pid || current.pid
    if (pid) {
      try { process.kill(pid) } catch { /* already gone */ }
    }
    const deadline = Date.now() + 5000
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 250))
      if (!(await alive())) break
    }
    child = null
    return serviceInfo()
  }

  async function request(path, options = {}) {
    if (!(await alive())) {
      throw new Error('海斗助手服务未启动。请打开「海斗助手」页面，点击「服务 开」启动，或调用 aram_service start。')
    }
    const response = await fetch(`${base}${path}`, {
      ...options,
      signal: options.signal || AbortSignal.timeout(180_000),
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(data.error || `海斗助手服务返回 HTTP ${response.status}`)
    return data
  }

  /**
   * DSH 0.3 moved route admission into WebServer's `auth` policy (the
   * default is required). Older DSH releases expose this helper instead, so
   * keep it as a guarded compatibility path rather than calling it blindly.
   */
  function legacyConnectionRejection(req) {
    const check = ctx.connection?.requestRejection
    return typeof check === 'function' ? check.call(ctx.connection, req) : undefined
  }

  /**
   * Relay page requests through DSH's own origin.  Electron loads the SPA as
   * app://app and file:// pages have an opaque origin, so a direct fetch to
   * 127.0.0.1 can be rejected by CORS/PNA even when the service is healthy.
   * The page uses /aram-api/*; DSH's web server forwards it to this handler.
   */
  async function proxy(req, res) {
    try {
      const rejection = legacyConnectionRejection(req)
      if (rejection !== undefined) {
        res.statusCode = rejection
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        res.setHeader('Cache-Control', 'no-store')
        res.end(JSON.stringify({
          ok: false,
          error: rejection === 401 ? 'Unauthorized' : 'Forbidden',
        }))
        return
      }
      if (!(await alive())) {
        res.statusCode = 503
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        res.setHeader('Cache-Control', 'no-store')
        res.end(JSON.stringify({
          ok: false,
          error: '海斗助手服务未启动。请打开插件页面，点击「服务 开」。',
        }))
        return
      }
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      const body = chunks.length ? Buffer.concat(chunks) : undefined
      const incoming = (req.url || '/').replace(/^\/aram-api/, '') || '/'
      const headers = { Accept: 'application/json' }
      if (req.headers['content-type']) headers['Content-Type'] = req.headers['content-type']
      const upstream = await fetch(`${base}${incoming}`, {
        method: req.method || 'GET',
        headers,
        body: req.method && !['GET', 'HEAD'].includes(req.method) ? body : undefined,
        signal: AbortSignal.timeout(180_000),
      })
      const payload = Buffer.from(await upstream.arrayBuffer())
      res.statusCode = upstream.status
      res.setHeader('Content-Type', upstream.headers.get('content-type') || 'application/json; charset=utf-8')
      res.setHeader('Cache-Control', 'no-store')
      res.end(payload)
    } catch (error) {
      res.statusCode = 502
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      res.end(JSON.stringify({
        ok: false,
        error: `海斗助手本地服务不可达：${error?.message || error}`,
      }))
    }
  }

  /** Start/stop/status control plane for the Python service (no auto-start). */
  async function control(req, res) {
    const path = (req.url || '/').replace(/^\/aram-control/, '') || '/status'
    const send = (status, payload) => {
      res.statusCode = status
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      res.setHeader('Cache-Control', 'no-store')
      res.end(JSON.stringify(payload))
    }
    try {
      const rejection = legacyConnectionRejection(req)
      if (rejection !== undefined) {
        return send(rejection, {
          ok: false,
          error: rejection === 401 ? 'Unauthorized' : 'Forbidden',
        })
      }
      if (req.method === 'GET' && path === '/status') {
        return send(200, await serviceInfo())
      }
      if (req.method === 'POST' && path === '/start') {
        await startService()
        return send(200, await serviceInfo())
      }
      if (req.method === 'POST' && path === '/stop') {
        await stopService()
        return send(200, await serviceInfo())
      }
      return send(404, { ok: false, error: 'not found' })
    } catch (error) {
      return send(500, { ok: false, running: false, error: String(error?.message || error) })
    }
  }

  const get = path => request(path)
  const post = (path, body) => request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body || {}),
  })

  async function dataNote() {
    try {
      if (!metaCache || Date.now() - metaAt > 60_000) {
        metaCache = await get('/meta')
        metaAt = Date.now()
      }
      return `数据 ${metaCache.patch || '--'} · ${metaCache.source || '--'} · ${metaCache.license || '--'}`
        + ` · 更新 ${metaCache.updated_label || '--'}；部分对局样本，相关不等于因果。`
    } catch {
      return '数据为部分对局样本；相关不等于因果。'
    }
  }

  const definitions = {}

  definitions.aram_status = {
    name: 'aram_status',
    description: 'Report the local ARAM: Mayhem data snapshot and current League client state: patch, sample size, '
      + 'data source, LCU connection, queue and current champion. Use it before making version-specific claims.',
    parameters: objectSchema({}, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async () => {
      const health = await get('/health')
      const snapshot = await get('/snapshot')
      const meta = snapshot.meta || {}
      const lcu = snapshot.lcu || {}
      const state = snapshot.champ_select
      const lines = [
        `数据：${meta.label || meta.patch || '--'}｜来源 ${meta.source || '--'}｜协议 ${meta.license || '--'}`,
        `样本：${Number(meta.matches || 0).toLocaleString('en-US')} 场｜更新 ${meta.updated_label || '--'}｜英雄 ${health.counts?.champions ?? '?'}｜海克斯 ${health.counts?.augments ?? '?'}`,
        `LCU：${lcu.connected ? `已连接（${lcu.phase}）` : '未连接'}${lcu.queue_name ? `｜队列 ${lcu.queue_id} ${lcu.queue_name}` : ''}${lcu.error ? `｜${lcu.error}` : ''}`,
      ]
      if (state?.my_champion_id) {
        lines.push(`我的英雄 ID：${state.my_champion_id}${snapshot.my_champion ? `（${snapshot.my_champion.champion.name}）` : ''}`)
      } else if (snapshot.my_champion?.champion) {
        lines.push(`当前英雄：${snapshot.my_champion.champion.name}（${snapshot.my_champion.champion.tier}，${snapshot.my_champion.champion.win_rate_label}）`)
      }
      lines.push('', '统计为部分国服对局样本；海克斯持有与获胜是相关关系，不是因果。')
      return lines.join('\n')
    },
  }

  definitions.aram_champion = {
    name: 'aram_champion',
    description: 'Look up one champion\'s ARAM: Mayhem win rate, tier, rank, recommended augments and build. '
      + 'Use champion names, aliases or numeric Riot champion IDs.',
    parameters: objectSchema({
      champion: { type: 'string', description: 'Champion name, alias or numeric ID, e.g. 亚索, Yasuo, 157.' },
      top: { type: 'integer', description: 'How many augment recommendations to include, 1-8. Default 5.' },
    }, ['champion']),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const top = Math.min(Math.max(Math.round(Number(args?.top ?? 5)) || 5, 1), 8)
      const data = await get(`/champion?champion=${encodeURIComponent(String(args?.champion ?? ''))}&top=${top}`)
      return `${fmtChampion(data.summary)}\n\n${await dataNote()}`
    },
  }

  definitions.aram_build = {
    name: 'aram_build',
    description: 'Get the ARAM: Mayhem starting items, core builds, boots, summoner spells, skill order and '
      + 'Weapon of Destiny item reference for one champion.',
    parameters: objectSchema({
      champion: { type: 'string', description: 'Champion name, alias or numeric ID.' },
    }, ['champion']),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const data = await get(`/build?champion=${encodeURIComponent(String(args?.champion ?? ''))}`)
      return `${data.champion.name}（${data.champion.title}）${data.champion.tier}｜胜率 ${data.champion.win_rate_label}\n\n`
        + (data.build ? buildBrief(data.build) : '暂无出装数据。')
        + (data.build?.notes ? `\n\n${data.build.notes}` : '')
        + `\n\n${await dataNote()}`
    },
  }

  definitions.aram_augment_rank = {
    name: 'aram_augment_rank',
    description: 'Rank augment choices for one champion. Omit augments to get the champion\'s top recommendations; '
      + 'pass a comma-separated list of names or IDs to compare specific cards.',
    parameters: objectSchema({
      champion: { type: 'string', description: 'Champion name, alias or numeric ID.' },
      augments: { type: 'string', description: 'Optional comma-separated augment names or IDs, e.g. 命运之武器,尤里卡.' },
      top: { type: 'integer', description: 'Maximum results, 1-10. Default 5.' },
    }, ['champion']),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const top = Math.min(Math.max(Math.round(Number(args?.top ?? 5)) || 5, 1), 10)
      const q = new URLSearchParams({
        champion: String(args?.champion ?? ''),
        augments: String(args?.augments ?? ''),
        top: String(top),
      })
      const data = await get(`/augments?${q}`)
      if (!data.evaluations?.length) return '没有找到对应的海克斯数据。'
      return `${data.evaluations.map((item, index) => `${index + 1}. ${fmtEval(item)}`).join('\n')}\n\n${await dataNote()}`
    },
  }

  definitions.aram_lcu = {
    name: 'aram_lcu',
    description: 'Read the local League client state without automating anything: game phase, queue, my champion, '
      + 'and the ARAM bench. Returns a clear disconnected state when the client or game is unavailable.',
    parameters: objectSchema({}, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async () => {
      const snapshot = await get('/snapshot')
      const lcu = snapshot.lcu || {}
      const state = snapshot.champ_select
      const lines = [
        `LCU：${lcu.connected ? '已连接' : '未连接'}｜阶段 ${lcu.phase || '--'}${lcu.queue_name ? `｜队列 ${lcu.queue_id} ${lcu.queue_name}` : ''}`,
      ]
      if (lcu.error) lines.push(`说明：${lcu.error}`)
      if (state) {
        lines.push(`我的英雄：${snapshot.my_champion?.champion?.name || state.my_champion_id || '未知'}`)
        const bench = snapshot.bench || []
        if (bench.length) {
          lines.push('备战席：' + bench.map(item => {
            const c = item.champion
            return `${c.name} ${c.tier} ${c.win_rate_label}`
          }).join('｜'))
        }
      } else if (snapshot.my_champion?.champion) {
        lines.push(`当前英雄：${snapshot.my_champion.champion.name}（${snapshot.my_champion.champion.tier}，${snapshot.my_champion.champion.win_rate_label}）`)
      }
      return lines.join('\n')
    },
  }

  definitions.aram_live = {
    name: 'aram_live',
    description: 'Read-only live match teams, levels, KDA, summoner spells and current items from Riot Live Client Data '
      + '(or LCU champ select when not yet in game). Never fabricates hidden enemy picks.',
    parameters: objectSchema({}, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async () => {
      const data = await get('/live')
      const live = data.live || {}
      if (!live.available) {
        return `当前未读取到实时对局数据：${live.error || '未在选人或对局中'}。`
      }
      const sourceLabel = live.source === 'live_client'
        ? `局内实时（${Math.floor((live.game_time || 0) / 60)}分${Math.floor((live.game_time || 0) % 60)}秒）`
        : '选人阶段（LCU 已公开数据）'
      const lines = [
        `状态：${sourceLabel}${live.stale ? ' · 使用最近缓存' : ''}`,
        '',
        fmtLiveTeam('敌方阵容', live.enemy_team),
        '',
        fmtLiveTeam('己方阵容', live.my_team),
      ]
      return lines.join('\n')
    },
  }

  definitions.aram_live_build = {
    name: 'aram_live_build',
    description: 'Recommend context-aware items, boots, quick counter components and build path based on own champion, '
      + 'ally composition, enemy champions and observed enemy items (plus optional selected augments).',
    parameters: objectSchema({
      champion: { type: 'string', description: 'Optional champion name/alias/ID override; omit to use current champion.' },
      augments: { type: 'string', description: 'Optional comma-separated selected augment names/IDs for synergy scoring.' },
      style: { type: 'string', description: 'Optional preferred style override (ad_crit, ad_onhit, ad_lethality, ad_bruiser, ap_burst, ap_dps, tank, enchanter).' },
    }, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const data = await post('/live/build', {
        champion: args?.champion || undefined,
        augments: args?.augments || '',
        style: args?.style || '',
      })
      return `${fmtLiveRecommendation(data.recommendation)}\n\n${await dataNote()}`
    },
  }

  definitions.aram_scan = {
    name: 'aram_scan',
    description: 'Run the local screen OCR scan for the in-game augment card selection. It reads the game client '
      + 'area only, maps card titles to augments, and ranks them for the current or specified champion. '
      + 'Use only when the user is in an ARAM: Mayhem game and asks about the current cards.',
    parameters: objectSchema({
      champion: { type: 'string', description: 'Optional champion name/ID; omit to use the champion detected in champ select.' },
      debug: { type: 'boolean', description: 'Write annotated strip, preprocessed image and OCR log to debug_output/.' },
    }, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const data = await post('/scan', { champion: args?.champion || undefined, debug: !!args?.debug })
      if (!data.ok) return `识别失败：${data.error || '未知原因'}`
      if (!data.matches?.length) return '没有识别到海克斯卡片。请确认游戏使用无边框/窗口化，并调整识别区域。'
      const lines = [`识别到 ${data.matches.length} 张卡片：${data.matches.map(item => `${item.name}（${Math.round(item.confidence * 100)}%）`).join(' / ')}`]
      if (data.champion) lines.push(`当前英雄：${data.champion.name}`)
      if (data.evaluations?.length) {
        lines.push('', '按当前英雄推荐：')
        data.evaluations.forEach((item, index) => lines.push(`${index + 1}. ${fmtEval(item)}`))
      }
      if (args?.debug) lines.push('', '调试截图与 OCR 日志已写入 debug_output/。')
      lines.push('', await dataNote())
      return lines.join('\n')
    },
  }

  definitions.aram_refresh = {
    name: 'aram_refresh',
    description: 'Download a new portable ARAM: Mayhem dataset from a URL and atomically replace the local cache. '
      + 'Only use when the user explicitly asks to refresh statistics or supplies a licensed data URL.',
    parameters: objectSchema({
      url: { type: 'string', description: 'Optional dataset JSON URL. Omit to use the configured stats_url.' },
    }, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const data = await post('/refresh', { url: args?.url || '' })
      const meta = data.meta || {}
      return `数据已更新：${meta.label || meta.patch || '--'}｜来源 ${meta.source || '--'}｜`
        + `英雄 ${data.meta?.counts?.champions ?? '?'}｜海克斯 ${data.meta?.counts?.augments ?? '?'}\n`
        + `${meta.license || '--'}；统计为部分对局样本。`
    },
  }

  definitions.aram_service = {
    name: 'aram_service',
    description: 'Start, stop or inspect the local ARAM: Mayhem Python service. The service does not auto-start; '
      + 'all data tools require it to be running.',
    parameters: objectSchema({
      action: {
        type: 'string',
        enum: ['start', 'stop', 'status'],
        description: 'start launches the local service; stop terminates it; status only reports whether it is running.',
      },
    }, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const action = String(args?.action || 'status')
      if (action === 'start') await startService()
      if (action === 'stop') await stopService()
      const info = await serviceInfo()
      if (info.running) {
        return `海斗助手服务正在运行（PID ${info.pid}${info.version ? `，v${info.version}` : ''}）。`
      }
      return info.starting ? '海斗助手服务正在启动…' : '海斗助手服务未运行。'
    },
  }

  definitions.aram_overlay = {
    name: 'aram_overlay',
    description: 'Open, close or inspect the always-on-top desktop icon for the ARAM: Mayhem assistant. '
      + 'The icon expands into champion, recommended augment and build views without opening the DSH page.',
    parameters: objectSchema({
      action: {
        type: 'string',
        enum: ['open', 'close', 'status'],
        description: 'open shows the desktop icon; close exits it; status only reports whether it is running.',
      },
    }, []),
    output: { schema: { type: 'string' }, render: (_args, value) => asText(value) },
    execute: async args => {
      const action = String(args?.action || 'open')
      if (!(await alive())) return '海斗助手服务未启动；请让用户先在页面点击「服务 开」，或调用 aram_service start。'
      if (action === 'status') {
        const data = await get('/overlay/status')
        return data.running
          ? `桌面图标正在运行（PID ${data.pid}）。`
          : '桌面图标当前未运行。'
      }
      if (action === 'close') {
        const data = await post('/overlay/stop', { persist: true })
        return data.running ? '关闭请求已发送，但进程仍在运行。' : '桌面图标已关闭；自动启动开关已关闭。'
      }
      const data = await post('/overlay/start', { persist: true })
      return data.running
        ? `桌面图标已打开（PID ${data.pid}）。点击图标展开英雄/推荐海克斯/出装。`
        : `桌面图标未启动：${data.note || '未知原因'}`
    },
  }

  for (const definition of Object.values(definitions)) ctx.tools.register(definition)

  ctx.effect(
    () => ctx.webServer.register({
      kind: 'prefix',
      path: '/aram-api',
      auth: 'required',
      handler: proxy,
    }),
    'aram-mayhem: local service proxy',
  )

  ctx.effect(
    () => ctx.webServer.register({
      kind: 'prefix',
      path: '/aram-control',
      auth: 'required',
      handler: control,
    }),
    'aram-mayhem: service control',
  )

  ctx.systemPrompt.section({
    name: 'aram-mayhem',
    order: 210,
    text: 'When the user asks about League of Legends ARAM: Mayhem (海克斯大乱斗) champions, augment choices, '
      + 'win rates, builds or the current client state, use the aram_status / aram_champion / aram_augment_rank / '
      + 'aram_build / aram_lcu / aram_live / aram_live_build tools instead of guessing. The local service does not auto-start; use aram_service '
      + 'to start/stop it when needed. '
      + 'Use aram_scan only when a game is running and the user '
      + 'asks about the cards currently on screen. State the patch and that the data is a partial sample; '
      + 'when giving statistics, mention the source and its CC BY-NC 4.0 non-commercial license. '
      + 'Never present correlation as causation. The plugin is read-only and must not automate picks or gameplay.',
  })

  // Intentionally no auto-start: the service and icon are started from the
  // page switches, the aram_service tool, or aram_overlay open.
  ctx.effect(() => () => {
    void stopService().catch(() => {})
  })
}
