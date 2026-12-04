window.__ModuleLoader__.load({
  id: 'aram-mayhem-dsh',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useEffect, useRef, useState } = React

    // Web and Electron (app://app) use the DSH same-origin relay; a plain
    // file:// page falls back to the loopback service, which allows null origin.
    const API = location.protocol === 'file:' ? 'http://127.0.0.1:8123' : '/aram-api'
    const CONTROL = '/aram-control'
    const AUTO_KEY = 'dsh.aram-mayhem.auto-scan.v1'
    const TABS = [
      { id: 'champ', label: '选人' },
      { id: 'augment', label: '推荐海克斯' },
      { id: 'build', label: '出装' },
    ]
    const TIER = {
      T0: { color: '#B8862F', bg: 'rgba(184,134,47,.12)' },
      T1: { color: '#238A78', bg: 'rgba(35,138,120,.12)' },
      T2: { color: '#4E78A8', bg: 'rgba(78,120,168,.12)' },
      T3: { color: '#7B8798', bg: 'rgba(123,135,152,.12)' },
    }
    // League augment rarity accents: silver / gold / prismatic.
    const RARITY = {
      prismatic: {
        color: '#8B5CF6',
        // Iridescent border, the same cyan → violet → gold reading as the
        // prismatic augment card frame in game.
        background: 'linear-gradient(135deg, rgba(92,225,230,.18), rgba(179,136,255,.22), rgba(255,209,102,.18)) padding-box, '
          + 'linear-gradient(135deg, #5CE1E6, #B388FF, #FFD166) border-box',
        border: '1px solid transparent',
      },
      gold: {
        color: '#A77B2C',
        bg: 'rgba(200,170,110,.16)',
        border: '1px solid #C8AA6E99',
      },
      silver: {
        color: '#6F7F94',
        bg: 'rgba(174,186,203,.16)',
        border: '1px solid #AEBACB99',
      },
    }

    const S = {
      page: {
        height: '100%', minHeight: 0, boxSizing: 'border-box', display: 'flex',
        flexDirection: 'column', padding: '18px 26px 14px', gap: 10,
        fontSize: 13, lineHeight: 1.55, overflow: 'hidden',
      },
      row: { display: 'flex', alignItems: 'center', gap: 8 },
      wrap: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' },
      title: { fontSize: 22, fontWeight: 650, margin: 0, letterSpacing: '-0.01em' },
      sub: { opacity: 0.64, fontSize: 12.5 },
      header: { display: 'flex', justifyContent: 'space-between', gap: 14, alignItems: 'flex-start', flexWrap: 'wrap', flexShrink: 0 },
      card: {
        border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.22))',
        background: 'var(--dsw-alias-card-fill, rgba(128,128,128,.055))',
        borderRadius: 14,
      },
      hero: {
        border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.22))',
        background: 'var(--dsw-alias-card-fill, rgba(128,128,128,.055))',
        borderRadius: 16, padding: 16,
      },
      chip: {
        display: 'inline-flex', alignItems: 'center', gap: 5, padding: '2px 8px',
        borderRadius: 999, border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.26))',
        fontSize: 11.5, lineHeight: 1.6, whiteSpace: 'nowrap',
      },
      btn: {
        border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.35))',
        background: 'transparent', color: 'inherit', borderRadius: 9,
        padding: '6px 12px', cursor: 'pointer', fontSize: 12.5,
      },
      primary: {
        border: '1px solid var(--dsw-alias-border-l3, rgba(128,128,128,.3))',
        background: 'var(--dsw-alias-button-primary-dimmed, rgba(128,128,128,.16))',
        color: 'var(--dsw-alias-label-primary, inherit)',
        borderRadius: 9, padding: '7px 14px', cursor: 'pointer', fontSize: 12.5,
      },
      input: {
        border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.3))',
        background: 'transparent', color: 'inherit', borderRadius: 9,
        padding: '7px 10px', fontSize: 12.5, width: 170, outline: 'none',
      },
      tab: on => ({
        border: 'none', borderBottom: `2px solid ${on ? 'var(--dsw-alias-brand-primary, #0F8A9D)' : 'transparent'}`,
        background: 'transparent', color: on ? 'var(--dsw-alias-brand-primary, #0F8A9D)' : 'inherit',
        opacity: on ? 1 : 0.65, padding: '7px 12px', cursor: 'pointer', fontSize: 13,
        fontWeight: on ? 650 : 500,
      }),
      section: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 10, margin: '4px 0 8px' },
      sectionTitle: { fontSize: 13, fontWeight: 650 },
      muted: { opacity: 0.62, fontSize: 12 },
      benchGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 8 },
      rowCard: {
        display: 'flex', alignItems: 'center', gap: 9, padding: '8px 10px',
        border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.2))', borderRadius: 11,
        background: 'transparent', color: 'inherit', textAlign: 'left', cursor: 'pointer', width: '100%',
      },
      metric: { display: 'flex', flexDirection: 'column', gap: 0, minWidth: 58 },
      metricV: { fontSize: 15, fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
      metricL: { fontSize: 10.5, opacity: 0.58, whiteSpace: 'nowrap' },
      bar: { height: 5, borderRadius: 999, background: 'var(--dsw-alias-border-l2, rgba(128,128,128,.2))', overflow: 'hidden' },
      body: { flex: 1, minHeight: 0, overflow: 'auto', paddingRight: 4, display: 'flex', flexDirection: 'column', gap: 10 },
      item: {
        display: 'inline-flex', alignItems: 'center', gap: 6, padding: '4px 8px',
        borderRadius: 8, border: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.22))',
        fontSize: 11.5, whiteSpace: 'nowrap',
      },
      skill: color => ({
        width: 28, height: 28, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        borderRadius: 7, border: `1px solid ${color}66`, color, background: `${color}18`,
        fontSize: 12.5, fontWeight: 700,
      }),
      banner: {
        border: '1px solid rgba(200,120,50,.35)', background: 'rgba(200,120,50,.08)',
        borderRadius: 10, padding: '8px 10px', fontSize: 12.5, flexShrink: 0,
      },
      error: {
        border: '1px solid rgba(200,70,70,.35)', background: 'rgba(200,70,70,.08)',
        borderRadius: 10, padding: '9px 11px', fontSize: 12.5, flexShrink: 0,
      },
    }

    const pct = (value, digits = 1) => typeof value === 'number' ? `${(value * 100).toFixed(digits)}%` : '--'

    async function get(path, timeout = 8000) {
      const response = await fetch(`${API}${path}`, { signal: AbortSignal.timeout(timeout) })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
      return data
    }

    async function post(path, body, timeout = 180000) {
      const response = await fetch(`${API}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
        body: JSON.stringify(body || {}),
        signal: AbortSignal.timeout(timeout),
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
      return data
    }

    async function controlGet(path = '/status', timeout = 5000) {
      const response = await fetch(`${CONTROL}${path}`, { signal: AbortSignal.timeout(timeout) })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
      return data
    }

    async function controlPost(path, timeout = 75000) {
      const response = await fetch(`${CONTROL}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
        body: '{}',
        signal: AbortSignal.timeout(timeout),
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
      return data
    }

    function Chip({ children, tone = 'normal', title }) {
      const color = tone === 'gold' ? '#B8862F' : tone === 'green' ? '#2F9E62'
        : tone === 'red' ? '#C05050' : undefined
      return h('span', {
        style: {
          ...S.chip,
          ...(color ? { color, borderColor: `${color}55`, background: `${color}10` } : {}),
        },
        title,
      }, children)
    }

    function Tier({ tier }) {
      const t = TIER[tier] || TIER.T2
      return h('span', {
        style: {
          display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
          minWidth: 26, height: 18, padding: '0 5px', borderRadius: 5,
          color: t.color, background: t.bg, border: `1px solid ${t.color}44`,
          fontSize: 10, fontWeight: 700,
        },
      }, tier || 'T2')
    }

    function Rarity({ rarity, label }) {
      const r = RARITY[rarity] || RARITY.gold
      return h('span', {
        style: {
          padding: '1px 5px', borderRadius: 4, fontSize: 10,
          color: r.color, background: r.bg || r.background,
          border: r.border || `1px solid ${r.color}44`,
        },
      }, label || rarity || '?')
    }

    const AVATAR_COLORS = ['#3A6B8E', '#6F5AA8', '#A86E3A', '#3E8078', '#9A5E72']

    function Avatar({ name, size = 38, tier }) {
      const initial = (name || '?').slice(0, 1)
      const color = AVATAR_COLORS[Math.abs((name || '').split('').reduce((a, ch) => a + ch.charCodeAt(0), 0)) % AVATAR_COLORS.length]
      const border = (TIER[tier] || TIER.T2).color
      return h('span', {
        style: {
          width: size, height: size, borderRadius: '50%', flex: '0 0 auto',
          display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
          color: '#fff', fontSize: Math.round(size * .4), fontWeight: 700,
          background: `linear-gradient(135deg, ${color}, ${color}99)`,
          border: `1px solid ${border}88`,
        },
      }, initial)
    }

    function Bar({ value, best }) {
      const width = Math.max(0, Math.min(100, Number(value) || 0))
      return h('div', { style: S.bar },
        h('div', {
          style: {
            width: `${width}%`, height: '100%', borderRadius: 999,
            background: best
              ? 'linear-gradient(90deg, #B8862F, #E0B962)'
              : 'linear-gradient(90deg, #2E8B8B, #4FC3B8)',
          },
        }))
    }

    function Metric({ value, label, color }) {
      return h('div', { style: S.metric },
        h('span', { style: { ...S.metricV, color: color || 'inherit' } }, value),
        h('span', { style: S.metricL }, label))
    }

    function ItemChip({ item }) {
      return h('span', { style: S.item, title: `${item.name} · ${item.total || 0} 金币` },
        h('span', {
          style: {
            width: 18, height: 18, borderRadius: 4, display: 'inline-flex',
            alignItems: 'center', justifyContent: 'center', fontSize: 9,
            background: 'var(--dsw-alias-interactive-bg-active, rgba(128,128,128,.18))',
            color: 'inherit', fontWeight: 700,
          },
        }, (item.name || '?').slice(0, 1)),
        h('span', null, item.name))
    }

    function HeroCard({ summary, preview, onReset }) {
      const c = summary.champion
      return h('div', { style: S.hero },
        h('div', { style: { ...S.row, alignItems: 'flex-start', gap: 13 } },
          h(Avatar, { name: c.name, size: 58, tier: c.tier }),
          h('div', { style: { flex: 1, minWidth: 0 } },
            h('div', { style: { ...S.row, gap: 7, flexWrap: 'wrap' } },
              h('span', { style: { fontSize: 20, fontWeight: 700 } }, c.name),
              h(Tier, { tier: c.tier }),
              preview ? h('button', { style: { ...S.btn, padding: '2px 8px', fontSize: 11 }, onClick: onReset }, '返回我的英雄') : null),
            h('div', { style: S.muted }, `${c.title || ''} · ${summary.style_label || '均衡强化'}`),
            h('div', { style: { ...S.row, gap: 14, marginTop: 10, flexWrap: 'wrap' } },
              h(Metric, { value: c.rank, label: '全服排名' }),
              h(Metric, { value: c.pick_rate_label, label: '选取率' }),
              h(Metric, { value: Number(c.games || 0).toLocaleString('en-US'), label: '样本' }))),
          h('div', { style: { textAlign: 'right', minWidth: 72 } },
            h('div', { style: { fontSize: 26, fontWeight: 750, letterSpacing: '-0.02em', fontVariantNumeric: 'tabular-nums' } }, c.win_rate_label),
            h('div', { style: S.muted }, '海斗胜率'))),
        h('div', { style: { marginTop: 12 } }, h(Bar, { value: c.win_rate * 100, best: c.tier === 'T0' || c.tier === 'T1' })),
        summary.top_augments?.length
          ? h('div', { style: { ...S.row, gap: 6, marginTop: 10, flexWrap: 'wrap' } },
              h('span', { style: S.muted }, '优先：'),
              summary.top_augments.slice(0, 3).map(item => h(Chip, {
                key: item.augment.id, tone: item.is_best ? 'gold' : 'normal',
                title: `推荐分 ${item.score}`,
              }, item.augment.name)))
          : null)
    }

    function BenchRow({ item, my, active, onClick }) {
      const c = item.champion
      const delta = my ? c.win_rate - my.champion.win_rate : null
      return h('button', {
        style: {
          ...S.rowCard,
          ...(active ? {
            borderColor: 'var(--dsw-alias-brand-primary, #0F8A9D)',
            boxShadow: 'inset 0 0 0 1px var(--dsw-alias-brand-primary, #0F8A9D)',
          } : {}),
        },
        onClick,
        title: '点击查看该英雄的出装与海克斯',
      },
        h(Avatar, { name: c.name, size: 32, tier: c.tier }),
        h('div', { style: { minWidth: 0, flex: 1 } },
          h('div', { style: { ...S.row, gap: 5 } },
            h('span', { style: { fontWeight: 600 } }, c.name),
            h(Tier, { tier: c.tier })),
          h('div', { style: { ...S.muted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } },
            item.top_augments?.[0] ? `首选 ${item.top_augments[0].augment.name}` : '暂无英雄样本')),
        h('div', { style: { textAlign: 'right', flex: '0 0 auto' } },
          h('div', { style: { fontWeight: 700, fontVariantNumeric: 'tabular-nums' } }, c.win_rate_label),
          h('div', {
            style: { ...S.muted, color: delta == null ? undefined : delta >= 0 ? '#2F9E62' : '#C05050' },
          }, delta == null ? '海斗胜率' : `${delta >= 0 ? '+' : ''}${(delta * 100).toFixed(1)} vs 我的`)))
    }

    function Candidate({ item }) {
      const best = item.is_best
      return h('div', {
        style: {
          ...S.card, padding: 11,
          ...(best ? { borderColor: 'rgba(184,134,47,.65)', background: 'rgba(184,134,47,.055)' } : {}),
        },
      },
        h('div', { style: { ...S.row, gap: 7 } },
          h('span', {
            style: {
              width: 24, height: 24, borderRadius: 12, flex: '0 0 auto',
              display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
              fontSize: 10, fontWeight: 700,
              color: best ? '#8a5d14' : 'inherit',
              background: best ? 'rgba(184,134,47,.14)' : 'rgba(128,128,128,.08)',
              border: `1px solid ${best ? 'rgba(184,134,47,.4)' : 'rgba(128,128,128,.22)'}`,
            },
          }, item.rank),
          h('span', {
            style: {
              fontWeight: 700, fontSize: 13.5, flex: '1 1 auto', minWidth: 0,
              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
            },
          }, item.augment.name),
          h(Rarity, { rarity: item.augment.rarity, label: item.augment.rarity_label }),
          h(Tier, { tier: item.tier }),
          h('span', { style: { fontSize: 19, fontWeight: 750, color: best ? '#B8862F' : 'inherit', fontVariantNumeric: 'tabular-nums' } }, Math.round(item.score)),
          h('span', { style: { ...S.muted, fontSize: 10 } }, '/100')),
        h('div', { style: { ...S.row, gap: 12, flexWrap: 'wrap', margin: '5px 0 6px' } },
          h('span', { style: { fontWeight: 650 } }, `胜率 ${item.win_rate_label}`),
          h('span', { style: { ...S.muted, color: item.delta >= 0 ? '#2F9E62' : '#C05050' } },
            `差值 ${item.delta_label}pp`),
          h('span', { style: S.muted }, `选取 ${item.pick_rate_label}`),
          h('span', { style: S.muted }, `样本 ${Number(item.games || 0).toLocaleString('en-US')}`),
          !item.champion_stats ? h('span', { style: S.muted }, '全服数据') : null),
        h(Bar, { value: item.score, best }),
        item.tags?.length
          ? h('div', { style: { ...S.wrap, gap: 4, marginTop: 6 } },
              item.tags.map(tag => h(Chip, { key: tag, tone: tag === '首选' ? 'gold' : tag.includes('偏低') ? 'red' : 'normal' }, tag)))
          : null)
    }

    function BuildView({ summary }) {
      if (!summary?.build) return h('div', { style: { ...S.card, padding: 16 } }, h('div', { style: S.muted }, '该英雄暂无出装数据。'))
      const b = summary.build
      const itemNames = items => (items || []).map(item => h(ItemChip, { key: item.id, item }))
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } },
        h('div', null,
          h('div', { style: S.section }, h('span', { style: S.sectionTitle }, '出门装'), h('span', { style: S.muted }, '按定位推荐')),
          h('div', { style: S.wrap }, itemNames(b.starting_items))),
        h('div', null,
          h('div', { style: S.section }, h('span', { style: S.sectionTitle }, '核心三件套'), h('span', { style: S.muted }, '统计样本')),
          (b.core_builds || []).map((core, index) => h('div', {
            key: index, style: { ...S.card, padding: '9px 10px', marginBottom: 7 },
          },
            h('div', { style: { ...S.row, gap: 6, marginBottom: 5 } },
              h('span', { style: { color: index === 0 ? '#B8862F' : undefined, fontWeight: 650, fontSize: 11.5 } },
                index === 0 ? '首选' : `方案 ${index + 1}`),
              h('span', { style: { flex: 1 } }),
              h('span', { style: { fontWeight: 650 } }, `${core.win_rate_label} 胜率`),
              h('span', { style: S.muted }, `${Number(core.games || 0).toLocaleString('en-US')} 局`),
              core.pick_rate_label ? h('span', { style: S.muted }, `选取 ${core.pick_rate_label}`) : null),
            h('div', { style: { ...S.wrap, gap: 3 } },
              (core.items || []).flatMap((item, itemIndex) => [
                itemIndex ? h('span', { key: `a${itemIndex}`, style: S.muted }, '→') : null,
                h(ItemChip, { key: item.id, item }),
              ]))))),
        h('div', null,
          h('div', { style: S.section }, h('span', { style: S.sectionTitle }, '鞋子与召唤师技能'), h('span', { style: S.muted }, '按定位 / 样本最高组合')),
          h('div', { style: { ...S.wrap, gap: 6 } },
            itemNames(b.boots),
            (b.spells || []).map(spell => h('span', { key: spell, style: S.chip }, spell)))),
        h('div', null,
          h('div', { style: S.section }, h('span', { style: S.sectionTitle }, '命运之武器'), h('span', { style: S.muted }, '首件传说参考')),
          h('div', { style: { ...S.card, padding: 10 } },
            b.destiny
              ? h('div', null,
                  h('div', { style: { ...S.wrap, gap: 6 } }, itemNames(b.destiny.items)),
                  h('div', { style: { ...S.muted, marginTop: 6 } },
                    `${b.destiny.win_rate_label} 胜率 · ${Number(b.destiny.games || 0).toLocaleString('en-US')} 局${b.destiny.note ? ` · ${b.destiny.note}` : ''}`))
              : h('div', { style: S.muted }, '该英雄暂无达标的命运之武器装备样本。'))),
        h('div', null,
          h('div', { style: S.section }, h('span', { style: S.sectionTitle }, '技能加点'), h('span', { style: S.muted }, '通用模板，非统计数据')),
          h('div', { style: { ...S.row, gap: 5, flexWrap: 'wrap' } },
            (b.skill_priority || []).map((skill, index) => h(React.Fragment, { key: skill + index },
              index ? h('span', { key: `arrow${index}`, style: S.muted }, '›') : null,
              h('span', { style: S.skill(['#4E78A8', '#238A78', '#8B5CF6'][index] || '#7B8798') }, skill))),
            h('span', { style: { ...S.skill('#B8862F'), marginLeft: 6 } }, 'R'),
            h('span', { style: { ...S.muted, marginLeft: 5 } }, '6 / 11 / 16 级')),
          b.skill_note ? h('div', { style: { ...S.muted, marginTop: 6 } }, b.skill_note) : null),
        h('div', { style: { ...S.muted, borderTop: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.2))', paddingTop: 10 } },
          b.notes || ''))
    }

    function Page() {
      const [snap, setSnap] = useState(null)
      const [loadError, setLoadError] = useState('')
      const [tab, setTab] = useState('champ')
      const [preview, setPreview] = useState(null)
      const [search, setSearch] = useState('')
      const [results, setResults] = useState([])
      const [searchBusy, setSearchBusy] = useState(false)
      const [searchError, setSearchError] = useState('')
      const [searchEmpty, setSearchEmpty] = useState(false)
      const [detected, setDetected] = useState([])
      const [evals, setEvals] = useState([])
      const [scanError, setScanError] = useState('')
      const [scanning, setScanning] = useState(false)
      const [scanCountdown, setScanCountdown] = useState(0)
      const [autoScan, setAutoScan] = useState(() => {
        try { return localStorage.getItem(AUTO_KEY) === '1' } catch { return false }
      })
      const [scanAt, setScanAt] = useState(0)
      const [serviceWait, setServiceWait] = useState(false)
      const [serviceOn, setServiceOn] = useState(null)
      const [serviceBusy, setServiceBusy] = useState(false)
      const [serviceError, setServiceError] = useState('')
      const [overlayOn, setOverlayOn] = useState(null)
      const [overlayBusy, setOverlayBusy] = useState(false)
      const [overlayError, setOverlayError] = useState('')
      const [wakeHotkeyOn, setWakeHotkeyOn] = useState(false)
      const [wakeHotkeyName, setWakeHotkeyName] = useState('Shift+Z')
      const [scanHotkeyName, setScanHotkeyName] = useState('Shift+X')
      const [wakeHotkeyBusy, setWakeHotkeyBusy] = useState(false)
      const [refreshing, setRefreshing] = useState(false)
      const [refreshError, setRefreshError] = useState('')
      const [refreshNote, setRefreshNote] = useState('')
      const scanRef = useRef(null)
      const scanningRef = useRef(false)
      const lastScanRef = useRef(0)
      const myIdRef = useRef(0)

      useEffect(() => {
        const timer = setTimeout(() => setServiceWait(true), 8000)
        return () => clearTimeout(timer)
      }, [])

      useEffect(() => {
        let alive = true
        const pull = async () => {
          try {
            const data = await controlGet('/status', 4000)
            if (!alive) return
            setServiceOn(!!data.running)
            setServiceError(data.error || '')
          } catch {
            if (alive) setServiceOn(false)
          }
        }
        pull()
        const timer = setInterval(pull, 3000)
        return () => { alive = false; clearInterval(timer) }
      }, [])

      useEffect(() => {
        if (!serviceOn) {
          setOverlayOn(false)
          return
        }
        let alive = true
        const pull = async () => {
          try {
            const data = await get('/overlay/status', 4000)
            if (!alive) return
            setOverlayOn(!!data.running)
            setWakeHotkeyOn(!!data.wake_hotkey)
            setWakeHotkeyName(data.wake_hotkey_name || 'Shift+Z')
            setScanHotkeyName(data.scan_hotkey_name || 'Shift+X')
            setOverlayError(data.pyside === false ? '缺少 PySide6，无法启动桌面图标' : '')
          } catch {
            if (alive) setOverlayOn(false)
          }
        }
        pull()
        const timer = setInterval(pull, 8000)
        return () => { alive = false; clearInterval(timer) }
      }, [serviceOn])

      useEffect(() => {
        if (!serviceOn) {
          setSnap(null)
          setLoadError('')
          return
        }
        let alive = true
        const pull = async () => {
          try {
            const data = await get('/snapshot', 6000)
            if (!alive) return
            setSnap(data)
            setLoadError('')
            if (data.last_scan && data.last_scan.at > lastScanRef.current) {
              lastScanRef.current = data.last_scan.at
              setDetected(data.last_scan.matches || [])
              setEvals(data.last_scan.evaluations || [])
              setScanAt(data.last_scan.at)
            }
          } catch (error) {
            if (alive) setLoadError(`${error?.message || error}（服务已启动，但请求失败）`)
          }
        }
        pull()
        const timer = setInterval(pull, 2000)
        return () => { alive = false; clearInterval(timer) }
      }, [serviceOn])

      const myId = snap?.champ_select?.my_champion_id || 0
      useEffect(() => {
        if (myId !== myIdRef.current) {
          myIdRef.current = myId
          setPreview(null)
          setEvals([])
          setDetected([])
          setScanError('')
          if (myId) setTab('champ')
        }
      }, [myId])

      useEffect(() => {
        try { localStorage.setItem(AUTO_KEY, autoScan ? '1' : '0') } catch { /* ignore */ }
      }, [autoScan])

      const active = preview || snap?.my_champion || null
      const scanChampionId = snap?.my_champion?.champion?.id || myId || active?.champion?.id || null
      const lcu = snap?.lcu || {}
      const canScan = !!lcu.in_game || lcu.phase === 'InProgress' || lcu.phase === 'Reconnect'

      const runScan = async (championOverride, { delayMs = 0 } = {}) => {
        if (scanningRef.current) return
        scanningRef.current = true
        if (delayMs > 0) {
          // The DSH page covers the game while it is focused.  Give the user
          // time to switch back to the game before the service captures the
          // screen; otherwise the title strip contains the DSH page itself.
          for (let remaining = Math.ceil(delayMs / 1000); remaining > 0; remaining -= 1) {
            setScanCountdown(remaining)
            await new Promise(resolve => setTimeout(resolve, 1000))
          }
          setScanCountdown(0)
        }
        setScanning(true)
        setScanError('')
        try {
          const body = { champion: championOverride || scanChampionId || undefined }
          const data = await post('/scan', body)
          if (!data.ok) {
            setScanError(data.error || '识别失败')
            setDetected([])
            setEvals([])
            return
          }
          setDetected(data.matches || [])
          setEvals(data.evaluations || [])
          if (!(data.matches || []).length && data.warning) setScanError(data.warning)
          setScanAt(data.at || Date.now() / 1000)
          lastScanRef.current = data.at || Date.now() / 1000
        } catch (error) {
          setScanError(String(error?.message || error))
        } finally {
          scanningRef.current = false
          setScanning(false)
        }
      }
      scanRef.current = runScan

      useEffect(() => {
        if (!autoScan || !canScan || tab !== 'augment') return
        const timer = setInterval(() => {
          // If the DSH page is focused it covers the game; a capture would only
          // see DSH text.  Skip automatic scans until the game is in front.
          if (!scanningRef.current && !document.hasFocus()) scanRef.current?.(scanChampionId)
        }, 6000)
        return () => clearInterval(timer)
      }, [autoScan, canScan, scanChampionId, tab])

      const doSearch = async () => {
        const q = search.trim()
        if (!q) return
        setSearchBusy(true)
        setSearchError('')
        setSearchEmpty(false)
        try {
          const data = await get(`/champions?q=${encodeURIComponent(q)}&limit=10`)
          setResults(data.champions || [])
          setSearchEmpty(!data.champions?.length)
        } catch (error) {
          setSearchError(String(error?.message || error))
        } finally {
          setSearchBusy(false)
        }
      }

      const chooseResult = async champion => {
        setSearchBusy(true)
        setSearchError('')
        setSearchEmpty(false)
        try {
          const data = await get(`/champion?champion=${champion.id}&top=5`)
          setPreview(data.summary)
          setTab('champ')
          setResults([])
          setSearch('')
        } catch (error) {
          setSearchError(String(error?.message || error))
        } finally {
          setSearchBusy(false)
        }
      }

      const resetPreview = () => {
        setPreview(null)
        setTab('champ')
      }

      const previewBench = async item => {
        setPreview(item)
        setTab('champ')
        try {
          const data = await get(`/champion?champion=${item.champion.id}&top=5`)
          setPreview(data.summary)
        } catch {
          // Keep the snapshot's top-three summary if the follow-up fails.
        }
      }

      const toggleService = async () => {
        if (serviceBusy || serviceOn === null) return
        const turningOff = !!serviceOn
        setServiceBusy(true)
        setServiceError('')
        try {
          const data = turningOff
            ? await controlPost('/stop', 15000)
            : await controlPost('/start', 75000)
          if (turningOff) {
            setServiceOn(false)
            setSnap(null)
            setOverlayOn(false)
            setDetected([])
            setEvals([])
            setScanError('')
            if (data.running) throw new Error(data.error || '服务关闭失败')
          } else if (data.running || data.starting) {
            setServiceOn(true)
            try {
              const overlay = await get('/overlay/status', 4000)
              setOverlayOn(!!overlay.running)
            } catch { /* status poll will catch up */ }
          } else {
            throw new Error(data.error || '服务启动失败')
          }
        } catch (error) {
          setServiceError(String(error?.message || error))
          try {
            const status = await controlGet('/status', 4000)
            setServiceOn(!!status.running)
          } catch { /* keep previous state */ }
        } finally {
          setServiceBusy(false)
        }
      }

      const syncLatest = async () => {
        if (refreshing) return
        if (!serviceOn) {
          setRefreshError('请先启动本地服务，再更新统计数据')
          return
        }
        const accepted = window.confirm(
          '将从 czgreat/aramhex-data 下载最新海克斯大乱斗快照并重建本地缓存。\n\n'
          + '数据协议：CC BY-NC 4.0，必须署名，禁止商业使用。是否继续？',
        )
        if (!accepted) return
        setRefreshing(true)
        setRefreshError('')
        setRefreshNote('')
        try {
          const data = await post('/sync-latest', { accept_license: true }, 600000)
          const info = data.meta || {}
          setRefreshNote(`已更新到 ${info.patch || '最新'} · ${info.updated_label || ''}`)
          try {
            const next = await get('/snapshot', 8000)
            setSnap(next)
          } catch { /* 2s polling will refresh */ }
        } catch (error) {
          setRefreshError(String(error?.message || error))
        } finally {
          setRefreshing(false)
        }
      }

      const toggleWakeHotkey = async () => {
        if (wakeHotkeyBusy || !serviceOn) return
        const turningOn = !wakeHotkeyOn
        if (turningOn) {
          const accepted = window.confirm(
            `${wakeHotkeyName} 唤醒 / ${scanHotkeyName} 扫描。\n`
            + 'Shift+Z / Shift+X 不与英雄联盟默认技能键直接冲突，但：\n'
            + '1. 在聊天框输入大写 Z/X 时也会触发；\n'
            + '2. 如果你自定义了这两个组合键，仍会冲突。\n'
            + '该快捷键只监听、不拦截游戏按键。仍要开启吗？',
          )
          if (!accepted) return
        }
        setWakeHotkeyBusy(true)
        try {
          const data = await post('/overlay/hotkey', { enabled: turningOn }, 8000)
          setWakeHotkeyOn(!!data.wake_hotkey)
          setWakeHotkeyName(data.wake_hotkey_name || 'Shift+Z')
          setScanHotkeyName(data.scan_hotkey_name || 'Shift+X')
        } catch (error) {
          setOverlayError(`快捷键：${error?.message || error}`)
        } finally {
          setWakeHotkeyBusy(false)
        }
      }

      const toggleOverlay = async () => {
        if (overlayBusy) return
        if (!serviceOn) {
          setOverlayError('请先启动本地服务，再打开桌面图标')
          return
        }
        const turningOff = !!overlayOn
        setOverlayBusy(true)
        setOverlayError('')
        try {
          const data = turningOff
            ? await post('/overlay/stop', { persist: true }, 15000)
            : await post('/overlay/start', { persist: true }, 25000)
          if (turningOff) {
            if (data.running) throw new Error(data.note || '图标仍在运行')
            setOverlayOn(false)
          } else {
            if (!data.running) throw new Error(data.note || '图标启动失败')
            setOverlayOn(true)
          }
        } catch (error) {
          setOverlayError(String(error?.message || error))
          try {
            const status = await get('/overlay/status', 4000)
            setOverlayOn(!!status.running)
          } catch { /* keep previous state */ }
        } finally {
          setOverlayBusy(false)
        }
      }

      const meta = snap?.meta || {}
      const bench = snap?.bench || []
      const me = snap?.my_champion || null
      const augmentName = active?.champion?.name || '等待英雄'
      const recommendations = active?.top_augments || []
      const scanChampionName = me?.champion?.name || augmentName
      const phase = lcu.phase || 'Disconnected'
      const phaseLabel = {
        ChampSelect: '选人阶段', InProgress: '对局中', Reconnect: '重连中',
        Lobby: '大厅', None: '空闲', Disconnected: '未连接', EndOfGame: '对局结束',
      }[phase] || phase

      const serviceSwitch = h('button', {
        type: 'button',
        role: 'switch',
        'aria-checked': !!serviceOn,
        'aria-label': '启动或关闭本地服务',
        title: '启动/关闭本地 Python 服务（不会自动启动）',
        disabled: serviceBusy || serviceOn === null,
        onClick: toggleService,
        style: {
          ...S.chip,
          fontFamily: 'inherit', fontSize: 11.5,
          cursor: serviceBusy || serviceOn === null ? 'wait' : 'pointer',
          background: serviceOn ? 'rgba(47,158,98,.12)' : 'transparent',
          borderColor: serviceOn ? '#2F9E62' : 'var(--dsw-alias-border-l2, rgba(128,128,128,.3))',
          opacity: serviceOn === null ? .6 : 1,
        },
      },
        h('span', {
          style: {
            width: 7, height: 7, borderRadius: '50%',
            background: serviceOn ? '#2F9E62' : '#8A8A8A',
          },
        }),
        `服务 ${serviceBusy ? '…' : serviceOn === null ? '…' : serviceOn ? '开' : '关'}`)

      if (serviceOn === false) {
        return h('div', { style: S.page },
          h('div', { style: S.header },
            h('div', null,
              h('h1', { style: S.title }, '海斗助手'),
              h('div', { style: S.sub }, 'ARAM: Mayhem · 按需启动')),
            serviceSwitch),
          h('div', { style: S.card, padding: 18 },
            h('div', { style: { fontWeight: 650, fontSize: 16, marginBottom: 6 } }, '本地服务未启动'),
            h('div', { style: S.muted }, '服务不会随插件自动启动，也不会一直占用后台。点击「启动服务」后才加载英雄、海克斯、出装和 LCU 数据；不用时请关闭服务。'),
            h('div', { style: { ...S.row, gap: 8, marginTop: 12, flexWrap: 'wrap' } },
              h('button', {
                type: 'button',
                style: { ...S.primary, opacity: serviceBusy ? .55 : 1 },
                disabled: serviceBusy,
                onClick: toggleService,
              }, serviceBusy ? '启动中…' : '启动服务')),
            serviceError ? h('div', { style: { ...S.error, marginTop: 10 } }, serviceError) : null,
            h('div', { style: { ...S.muted }, 'data-testid': 'service-note' },
              '启动服务时会一并显示桌面图标；图标可在右上角单独关闭，服务关闭时会一并停止。')),
          h('div', { style: S.muted },
            '数据依赖本地 Python 服务（127.0.0.1:8123）。'))
      }

      if (!snap && serviceOn === null) {
        return h('div', { style: { ...S.page, justifyContent: 'center', alignItems: 'center', opacity: .75 }, role: 'status' },
          '正在检测本地服务…')
      }

      if (!snap && loadError) {
        if (!serviceWait) {
          return h('div', { style: { ...S.page, justifyContent: 'center', alignItems: 'center', opacity: .7 }, role: 'status' },
            '服务已启动，正在连接数据…')
        }
        return h('div', { style: S.page },
          h('div', { style: S.header },
            h('div', null, h('h1', { style: S.title }, '海斗助手'), h('div', { style: S.sub }, 'ARAM: Mayhem · 服务已启动但数据不可用')),
            serviceSwitch),
          h('div', { style: S.error, role: 'alert' },
            h('div', { style: { fontWeight: 650, marginBottom: 4 } }, '本地服务已启动，但数据请求失败'),
            h('div', null, loadError),
            h('div', { style: { ...S.muted, marginTop: 6 } }, '可以先关闭服务，再重新启动；也可以检查 Python 日志 logs\\dsh-service.log。'),
            h('button', { style: { ...S.btn, marginTop: 8 }, onClick: toggleService }, '关闭服务')),
          h('div', { style: { ...S.card, padding: 16, marginTop: 8 } },
            h('div', { style: { fontWeight: 650, marginBottom: 6 } }, '仍无法启动时'),
            h('div', { style: S.muted }, '在插件目录运行：python scripts/dsh_service.py --port 8123 --root .'),
            h('div', { style: { ...S.muted, marginTop: 4 } }, '或检查 Python 依赖：python -m pip install -r requirements-dsh.txt')))
      }
      if (!snap) {
        return h('div', { style: { ...S.page, justifyContent: 'center', alignItems: 'center', opacity: .65 }, role: 'status' }, '正在连接海斗助手服务…')
      }

      return h('div', { style: S.page },
        h('div', { style: S.header },
          h('div', null,
            h('h1', { style: S.title }, '海斗助手'),
            h('div', { style: S.sub }, `ARAM: Mayhem · ${meta.patch || '--'} · ${meta.source || '本地数据'}`)),
          h('div', { style: { ...S.row, gap: 7, flexWrap: 'wrap', justifyContent: 'flex-end' } },
            h(Chip, { tone: 'gold' }, `数据 ${meta.patch || '--'}`),
            h(Chip, { tone: lcu.connected ? 'green' : 'normal', title: lcu.error || undefined },
              `LCU ${lcu.connected ? '已连接' : '未连接'}`),
            h(Chip, null, phaseLabel),
            h('button', {
              type: 'button',
              title: '从 AramHex 拉取最新快照并重建本地缓存（CC BY-NC 4.0）',
              disabled: refreshing || !serviceOn,
              onClick: syncLatest,
              style: {
                ...S.chip,
                fontFamily: 'inherit', fontSize: 11.5,
                cursor: refreshing || !serviceOn ? 'not-allowed' : 'pointer',
                opacity: refreshing || !serviceOn ? .6 : 1,
              },
            }, refreshing ? '更新中…' : '更新数据'),
            h('button', {
              type: 'button',
              title: wakeHotkeyOn
                ? `关闭快捷唤醒/扫描（${wakeHotkeyName} / ${scanHotkeyName}）`
                : `开启 ${wakeHotkeyName} 唤醒、${scanHotkeyName} 扫描；与英雄联盟默认 Shift+技能施法冲突`,
              disabled: wakeHotkeyBusy || !serviceOn,
              onClick: toggleWakeHotkey,
              style: {
                ...S.chip,
                fontFamily: 'inherit', fontSize: 11.5,
                cursor: wakeHotkeyBusy || !serviceOn ? 'not-allowed' : 'pointer',
                opacity: wakeHotkeyBusy || !serviceOn ? .6 : 1,
                background: wakeHotkeyOn ? 'rgba(201,139,43,.12)' : 'transparent',
                borderColor: wakeHotkeyOn ? '#C98B2B' : undefined,
              },
            }, wakeHotkeyBusy ? '快捷键…' : `快捷键 ${wakeHotkeyName}/${scanHotkeyName} ${wakeHotkeyOn ? '开' : '关'}`),
            serviceSwitch,
            h('button', {
              type: 'button',
              role: 'switch',
              'aria-checked': !!overlayOn,
              'aria-label': '显示屏幕置顶桌面图标',
              title: serviceOn ? '显示或隐藏屏幕置顶的海斗助手图标' : '请先启动本地服务',
              disabled: overlayBusy || overlayOn === null || !serviceOn,
              onClick: toggleOverlay,
              style: {
                ...S.chip,
                fontFamily: 'inherit', fontSize: 11.5,
                cursor: overlayBusy || overlayOn === null || !serviceOn ? 'not-allowed' : 'pointer',
                background: overlayOn ? 'rgba(47,158,98,.12)' : 'transparent',
                borderColor: overlayOn ? '#2F9E62' : 'var(--dsw-alias-border-l2, rgba(128,128,128,.3))',
                opacity: overlayOn === null || !serviceOn ? .6 : 1,
              },
            },
              h('span', {
                style: {
                  width: 7, height: 7, borderRadius: '50%',
                  background: overlayOn ? '#2F9E62' : '#8A8A8A',
                },
              }),
              `桌面图标 ${overlayBusy || overlayOn === null ? '…' : overlayOn ? '开' : '关'}`),
            h('input', {
              style: S.input, value: search, placeholder: '搜索英雄，如 亚索',
              'aria-label': '搜索英雄',
              onChange: event => {
                setSearch(event.target.value)
                setSearchError('')
                setSearchEmpty(false)
              },
              onKeyDown: event => { if (event.key === 'Enter') doSearch() },
            }),
            h('button', { style: S.btn, onClick: doSearch, disabled: searchBusy }, searchBusy ? '…' : '查询'))),

        loadError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, `服务暂时不可用：${loadError}`) : null,
        serviceError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, `本地服务：${serviceError}`) : null,
        overlayError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, `桌面图标：${overlayError}`) : null,
        refreshError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, `数据更新：${refreshError}`) : null,
        refreshNote ? h('div', { style: { ...S.muted, flexShrink: 0 } }, `数据更新：${refreshNote}`) : null,
        !lcu.connected && lcu.error
          ? h('div', { style: { ...S.muted, flexShrink: 0 } }, `LCU：${lcu.error}。仍可搜索英雄；进入对局后可手动扫描。`)
          : null,
        lcu.connected && !lcu.is_mayhem && lcu.queue_id
          ? h('div', { style: S.banner }, `当前队列：${lcu.queue_name || lcu.queue_id}。海斗统计仅供参考。`)
          : null,
        searchError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, searchError) : null,
        searchEmpty
          ? h('div', { style: { ...S.muted, flexShrink: 0 } }, '没有找到匹配的英雄。')
          : null,
        results.length
          ? h('div', { style: { ...S.card, padding: 10, flexShrink: 0 } },
              h('div', { style: { ...S.muted, marginBottom: 6 } }, '搜索结果'),
              h('div', { style: S.wrap },
                results.map(item => h('button', {
                  key: item.id, style: S.btn, onClick: () => chooseResult(item),
                }, `${item.name} ${item.tier} ${item.win_rate_label}`))))
          : null,

        h('div', {
          style: { ...S.row, gap: 3, borderBottom: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.2))', flexShrink: 0 },
          role: 'tablist', 'aria-label': '海斗助手页签',
        },
          TABS.map(item => h('button', {
            key: item.id, style: S.tab(tab === item.id), onClick: () => setTab(item.id),
            role: 'tab', 'aria-selected': tab === item.id, type: 'button',
          }, item.label, item.id === 'augment' && evals.length ? ' ●' : ''))),

        h('div', { style: S.body },
          tab === 'champ'
            ? h(React.Fragment, null,
                active
                  ? h(HeroCard, { summary: active, preview: !!preview, onReset: resetPreview })
                  : h('div', { style: { ...S.card, padding: 20, textAlign: 'center' } },
                      h('div', { style: { fontWeight: 650, marginBottom: 5 } }, '等待选人'),
                      h('div', { style: S.muted }, '连接客户端后自动读取你的英雄；也可以在上方搜索英雄查看数据。')),
                bench.length
                  ? h('div', null,
                      h('div', { style: S.section },
                        h('span', { style: S.sectionTitle }, '备战席'),
                        h('span', { style: S.muted }, `${bench.length} 位可选 · 点击预览`)),
                      h('div', { style: S.benchGrid },
                        bench.map(item => h(BenchRow, {
                          key: item.champion.id, item, my: me, active: preview?.champion?.id === item.champion.id,
                          onClick: () => previewBench(item),
                        }))))
                  : null,
                h('div', { style: S.muted },
                  `数据快照：${meta.matches ? Number(meta.matches).toLocaleString('en-US') + ' 场' : '--'} · 更新 ${meta.updated_label || '--'}。`
                  + ' 统计为部分对局样本，胜率与选取是相关关系。'))
            : tab === 'augment'
              ? h(React.Fragment, null,
                  h('div', { style: { ...S.card, padding: '9px 11px' } },
                    h('div', { style: { ...S.row, gap: 9, flexWrap: 'wrap' } },
                      h(Avatar, { name: augmentName, size: 32, tier: active?.champion?.tier }),
                      h('div', { style: { flex: 1, minWidth: 130 } },
                        h('div', { style: { fontWeight: 650 } }, augmentName),
                        h('div', { style: S.muted }, active
                          ? `${active.champion.title || ''} · 胜率 ${active.champion.win_rate_label} · ${active.champion.tier}`
                          : '先选择英雄，或等待 LCU 选人')),
                      h('label', {
                        style: { ...S.row, gap: 5, fontSize: 11.5, opacity: .75, cursor: 'pointer' },
                        title: '仅在本页签打开时，每 6 秒扫描一次游戏客户区',
                      },
                        h('input', {
                          type: 'checkbox', checked: autoScan,
                          onChange: event => setAutoScan(event.target.checked),
                        }), '自动扫描 6s'),
                      h('button', {
                        style: { ...S.primary, opacity: scanning ? .55 : 1 },
                        disabled: scanning,
                        onClick: () => runScan(scanChampionId, { delayMs: 3000 }),
                        title: '点击后 3 秒再截图，请在这 3 秒内切回游戏画面并让海克斯卡片保持可见',
                      }, scanCountdown ? `请切回游戏 ${scanCountdown}` : scanning ? '识别中…' : '扫描（3秒后）'))),
                  h('div', { style: { ...S.muted, marginTop: 6, fontSize: 11.5 } },
                    '扫描会先倒计时 3 秒：请在这 3 秒内切回游戏，并让海克斯卡片保持可见。DSH 窗口盖住游戏时只能OCR到DSH页面。'),
                  scanError ? h('div', { style: S.error, role: 'alert', 'aria-live': 'polite' }, scanError) : null,
                  !canScan
                    ? h('div', { style: { ...S.card, padding: 16, ...S.muted } },
                        '进入对局后，海克斯三选一出现时可扫描当前卡片；即使 LCU 未连接，也可以手动扫描。'
                        + '建议使用无边框/窗口化；首次 OCR 会加载本地模型，只读取游戏客户区。')
                    : null,
                  evals.length
                    ? h(React.Fragment, null,
                        h('div', { style: S.section },
                          h('span', { style: S.sectionTitle }, `本局识别 · ${scanChampionName}`),
                          h('span', { style: S.muted }, `${evals.length} 张 · 按推荐度排序${scanAt ? ' · ' + new Date(scanAt * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : ''}`)),
                        evals.map(item => h(Candidate, { key: 'scan-' + item.augment.id, item })),
                        h('div', { style: S.muted },
                          '本局识别按当前客户端英雄评分；推荐分 = 英雄专属胜率（向全服收缩）+ 全服强度。'))
                    : detected.length
                      ? h('div', { style: { ...S.card, padding: 12 } },
                          h('div', { style: { fontWeight: 650, marginBottom: 5 } }, '识别到卡片'),
                          h('div', { style: S.wrap }, detected.map(item => h(Chip, { key: item.id }, `${item.name} ${Math.round((item.confidence || 0) * 100)}%`))))
                      : null,
                  h('div', { style: S.section },
                    h('span', { style: S.sectionTitle }, `版本推荐 · ${augmentName}`),
                    h('span', { style: S.muted }, recommendations.length
                      ? `${recommendations.length} 个 · 英雄专属 + 全服样本`
                      : '暂无英雄推荐')),
                  recommendations.length
                    ? recommendations.map(item => h(Candidate, { key: 'rec-' + item.augment.id, item }))
                    : h('div', { style: { ...S.card, padding: 18, textAlign: 'center' } },
                        h('div', { style: { fontWeight: 650, marginBottom: 5 } }, active ? '暂无该英雄的推荐' : '还没有选择英雄'),
                        h('div', { style: S.muted }, active
                          ? '该英雄在本版本没有足够的海克斯样本。'
                          : '等待 LCU 选人，或在上方搜索英雄后查看推荐。')),
                  h('div', { style: S.muted },
                    '推荐分 = 英雄专属胜率（向全服收缩）+ 全服强度；低样本会被压低。'
                    + ' 差值单位为百分点。'))
              : h(React.Fragment, null,
                  active
                    ? h('div', { style: { ...S.row, gap: 7, marginBottom: 2 } },
                        h(Avatar, { name: active.champion.name, size: 30, tier: active.champion.tier }),
                        h('span', { style: { fontWeight: 700 } }, active.champion.name),
                        h(Tier, { tier: active.champion.tier }),
                        preview ? h('button', { style: { ...S.btn, padding: '2px 8px', fontSize: 11 }, onClick: resetPreview }, '返回我的英雄') : null)
                    : h('div', { style: { ...S.card, padding: 18, textAlign: 'center' } },
                        h('div', { style: { fontWeight: 650, marginBottom: 5 } }, '还没有选择英雄'),
                        h('div', { style: S.muted }, '等待 LCU 选人，或在上方搜索英雄后查看出装。')),
                  active ? h(BuildView, { summary: active }) : null)),

        h('div', {
          style: {
            ...S.row, justifyContent: 'space-between', gap: 8, flexWrap: 'wrap',
            borderTop: '1px solid var(--dsw-alias-border-l2, rgba(128,128,128,.2))',
            paddingTop: 8, flexShrink: 0, fontSize: 11, opacity: .62,
          },
        },
          h('span', null, `数据 ${meta.patch || '--'} · ${meta.source || '--'} · ${meta.license || '--'}`),
          h('span', null, `服务 127.0.0.1:8123${lcu.summoner ? ' · ' + lcu.summoner : ''}`)))
    }

    function Icon({ size = 20, active = false }) {
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
        stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round',
        style: { display: 'block', color: active ? 'var(--dsw-alias-brand-primary)' : 'currentColor' },
        'aria-hidden': true, focusable: false,
      },
        h('path', { d: 'M12 2.6l7.2 4.1v8.1L12 19l-7.2-4.2V6.7L12 2.6z' }),
        h('path', { d: 'M12 7.2l3.4 2v4.1L12 15.5l-3.4-2.2V9.2L12 7.2z', opacity: 0.55 }),
        h('path', { d: 'M8.4 19.1L12 21.5l3.6-2.4' }))
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist',
          id: 'aram-mayhem',
          order: 25,
          label: () => '海斗助手',
        }, Icon))

        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main',
          key: 'aram-mayhem',
        }, Page))
      },
    }
  },
})
