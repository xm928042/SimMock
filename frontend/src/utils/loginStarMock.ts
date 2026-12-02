export type StarMockFmt =
  | 'JSON'
  | 'XML'
  | 'HTML'
  | 'CSV'
  | 'YAML'
  | 'TEXT'
  | 'HTTP'
  | 'ASSET'
  | 'GQL'
  | 'SSE'
  | 'WS'
  | 'RPC'
  | 'CHASE'

export type StarMockTone = 'indigo' | 'sky' | 'slate' | 'violet' | 'emerald' | 'amber'
export type StarMockWidth = 'compact' | 'medium' | 'wide'
export type StarMockStatusTone = 'ok' | 'info' | 'warn' | 'err'

export interface StarMockTarget {
  id: number
  kind: 'normal' | 'runner'
  taps: number
}

export interface StarMockI18n {
  escaped: string
  almost: string
  remaining: (n: number) => string
  caught: string
  title: string
}

export interface StarMockPayload {
  archetype: string
  fmt: StarMockFmt
  tone: StarMockTone
  width: StarMockWidth
  method: string
  path: string
  status: number
  statusTone: StarMockStatusTone
  ok: boolean
  ms: number
  footTag: string
  html: string
  gold?: boolean
  achieve?: boolean
}

export interface StarMockGenerateOptions {
  now?: Date
}

export interface StarMockSession {
  readonly seed: number
  generate: (target: StarMockTarget, i18n: StarMockI18n, opts?: StarMockGenerateOptions) => StarMockPayload
  reset: (nextSeed?: number) => void
}

export function createSessionSeed(): number {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
    const buf = new Uint32Array(1)
    cryptoObj.getRandomValues(buf)
    if (buf[0] !== 0) return buf[0] >>> 0
  }
  return (Date.now() ^ Math.floor(Math.random() * 0xffffffff)) >>> 0 || 0x9e3779b9
}

export function mix32(n: number): number {
  let x = n >>> 0
  x ^= x >>> 16
  x = Math.imul(x, 0x85ebca6b) >>> 0
  x ^= x >>> 13
  x = Math.imul(x, 0xc2b2ae35) >>> 0
  x ^= x >>> 16
  return x >>> 0
}

export function mulberry32(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export function escHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => {
    switch (c) {
      case '&':
        return '&amp;'
      case '<':
        return '&lt;'
      case '>':
        return '&gt;'
      case '"':
        return '&quot;'
      default:
        return '&#39;'
    }
  })
}

const K = (k: string) => `<span class="sj-k">"${escHtml(k)}"</span>`
const JK = (k: string) => `<span class="sj-k">${escHtml(JSON.stringify(k))}</span>`
const V = (v: string) => `<span class="sj-v">"${escHtml(v)}"</span>`
const JV = (v: string) => `<span class="sj-v">${escHtml(JSON.stringify(v))}</span>`
const RAW_V = (v: string) => `<span class="sj-v">${escHtml(v)}</span>`
const N = (v: string | number) => `<span class="sj-n">${escHtml(String(v))}</span>`
const B = (v: boolean) => `<span class="sj-b">${v ? 'true' : 'false'}</span>`
const T = (v: string) => `<span class="sj-t">${escHtml(v)}</span>`
const C = (v: string) => `<span class="sj-c">${escHtml(v)}</span>`
const YK = (k: string) => `<span class="sj-k">${escHtml(k)}</span>`
const ATTR = (k: string, v: string) => `${YK(k)}=${V(v)}`

function isPrimitive(v: unknown): boolean {
  return v === null || typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean'
}

export function renderJson(value: unknown, indent = 0): string {
  if (value === null) return '<span class="sj-b">null</span>'
  if (typeof value === 'boolean') return B(value)
  if (typeof value === 'number') return N(value)
  if (typeof value === 'string') return JV(value)

  const pad = '  '.repeat(indent)
  const childPad = '  '.repeat(indent + 1)

  if (Array.isArray(value)) {
    if (value.length === 0) return '[]'
    if (value.length <= 4 && value.every(isPrimitive)) {
      const rendered = value.map((item) => renderJson(item, indent + 1)).join(', ')
      if (rendered.length <= 160) return `[${rendered}]`
    }
    const lines = value.map((item) => `${childPad}${renderJson(item, indent + 1)}`)
    return `[\n${lines.join(',\n')}\n${pad}]`
  }

  const entries = Object.entries(value as Record<string, unknown>).filter(([, v]) => v !== undefined)
  if (entries.length === 0) return '{}'
  const lines = entries.map(([k, v]) => `${childPad}${JK(k)}: ${renderJson(v, indent + 1)}`)
  return `{\n${lines.join(',\n')}\n${pad}}`
}

function formatDateYmd(d: Date): string {
  return d.toISOString().slice(0, 10)
}

function recentIso(rnd: () => number, now: Date, minSec = 5, maxSec = 72 * 3600): string {
  const offsetMs = (minSec + Math.floor(rnd() * (maxSec - minSec + 1))) * 1000
  return new Date(now.getTime() - offsetMs).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

function futureIso(rnd: () => number, baseIso: string, minDays = 7, maxDays = 90): string {
  const baseMs = Date.parse(baseIso)
  const addDays = minDays + Math.floor(rnd() * (maxDays - minDays + 1))
  return new Date(baseMs + addDays * 86_400_000).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

function pickLatency(rnd: () => number): { ms: number; footTag: string } {
  const roll = rnd()
  if (roll < 0.85) {
    return { ms: 6 + Math.floor(rnd() * 90), footTag: 'mock hit' }
  }
  if (roll < 0.97) {
    return { ms: 110 + Math.floor(rnd() * 251), footTag: 'mock hit' }
  }
  return { ms: 850 + Math.floor(rnd() * 1451), footTag: 'weak net · mock hit' }
}

interface Ctx {
  rnd: () => number
  now: Date
  ms: number
  footTag: string
  pick: <T>(arr: readonly T[]) => T
  num: (min: number, max: number) => number
  hex: (len: number) => string
  slug: () => string
}

const SLUG_NOUNS = [
  'gateway', 'ledger', 'beacon', 'harbor', 'atlas', 'canary', 'prism', 'pulse',
  'vault', 'relay', 'orbit', 'cipher', 'vector', 'bridge', 'matrix', 'sprint',
  'anchor', 'stream', 'kernel', 'cache', 'broker', 'portal', 'studio', 'nexus',
] as const

const BUYER_PROFILES = [
  { name: 'Lin Wei', domain: 'acme.io' },
  { name: 'Maya Chen', domain: 'northstar.dev' },
  { name: 'Liam Brooks', domain: 'finops.co' },
  { name: 'Sora Tanaka', domain: 'kumo.jp' },
  { name: 'Noah Patel', domain: 'cloudyard.io' },
  { name: 'Elena Novak', domain: 'verve.eu' },
  { name: 'Grace Park', domain: 'signal.app' },
  { name: 'Owen Zhang', domain: 'simlab.org' },
] as const

const CATALOG_ITEMS = [
  { sku: 'SKU-KB87', name: 'Tactile Keycap Set', usdCents: 3850 },
  { sku: 'SKU-HB04', name: 'USB-C 10Gbps Hub', usdCents: 5400 },
  { sku: 'SKU-DM12', name: 'Wool Desk Mat', usdCents: 2600 },
  { sku: 'SKU-MA09', name: 'Dual Monitor Arm', usdCents: 11900 },
  { sku: 'SKU-NV02', name: 'NVMe Enclosure', usdCents: 4200 },
  { sku: 'SKU-CH15', name: 'GaN 65W Charger', usdCents: 3600 },
  { sku: 'SKU-MC03', name: 'Desk Condenser Mic', usdCents: 8900 },
  { sku: 'SKU-ST11', name: 'Aluminum Laptop Stand', usdCents: 4500 },
] as const

const CURRENCIES = [
  { code: 'USD', rate: 1, minorUnit: 2 },
  { code: 'EUR', rate: 0.92, minorUnit: 2 },
  { code: 'CNY', rate: 7.2, minorUnit: 2 },
  { code: 'JPY', rate: 150, minorUnit: 0 },
] as const

const SERVICE_NAMES = [
  'order-core', 'billing-api', 'auth-gateway', 'notify-relay',
  'search-index', 'media-worker', 'edge-router', 'ledger-sync',
] as const

const REGIONS = ['ap-east-1', 'us-west-2', 'eu-central-1', 'ap-northeast-1'] as const

function toMoney(minor: number, minorUnit: number): number {
  if (minorUnit === 0) return Math.round(minor)
  return Number((minor / 100).toFixed(minorUnit))
}

function buildJsonOrder(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const cc = ctx.pick(CURRENCIES)
  const count = ctx.num(1, 3)
  const pool = [...CATALOG_ITEMS]
  const picked: Array<{ sku: string; name: string; qty: number; unit_price: number; line_minor: number }> = []

  for (let i = 0; i < count; i++) {
    const idx = ctx.num(0, pool.length - 1)
    const item = pool.splice(idx, 1)[0]
    const qty = ctx.num(1, 3)
    const unitMinor = cc.minorUnit === 0
      ? Math.round((item.usdCents / 100) * cc.rate / 10) * 10
      : Math.round(item.usdCents * cc.rate)
    const lineMinor = unitMinor * qty
    picked.push({
      sku: item.sku,
      name: item.name,
      qty,
      unit_price: toMoney(unitMinor, cc.minorUnit),
      line_minor: lineMinor,
    })
  }

  const subtotalMinor = picked.reduce((acc, it) => acc + it.line_minor, 0)
  const discountMinor = ctx.rnd() < 0.5
    ? 0
    : cc.minorUnit === 0
      ? Math.min(Math.floor(subtotalMinor * 0.1 / 10) * 10, 1500)
      : Math.min(Math.round(subtotalMinor * 0.1), 2500)
  const shippingMinor = ctx.rnd() < 0.5
    ? 0
    : cc.minorUnit === 0
      ? 600
      : Math.round(600 * cc.rate)
  const totalMinor = subtotalMinor - discountMinor + shippingMinor
  const buyer = ctx.pick(BUYER_PROFILES)
  const email = `${buyer.name.toLowerCase().replace(/\s+/g, '.')}@${buyer.domain}`
  const orderId = `ord_${ctx.hex(8)}`

  const body = {
    order_id: orderId,
    currency: cc.code,
    buyer: {
      name: buyer.name,
      email,
      vip: ctx.rnd() < 0.45,
    },
    items: picked.map(({ sku, name, qty, unit_price }) => ({ sku, name, qty, unit_price })),
    subtotal: toMoney(subtotalMinor, cc.minorUnit),
    discount: toMoney(discountMinor, cc.minorUnit),
    shipping: toMoney(shippingMinor, cc.minorUnit),
    total: toMoney(totalMinor, cc.minorUnit),
    placed_at: recentIso(ctx.rnd, ctx.now, 30, 48 * 3600),
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'wide',
    method: 'GET',
    path: `/api/v1/orders/${orderId}`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonPage(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const resource = ctx.pick(['users', 'invoices', 'deployments', 'audit-events'] as const)
  const perPage = ctx.pick([10, 20, 50] as const)
  const total = ctx.num(18, 420)
  const maxPage = Math.max(1, Math.ceil(total / perPage))
  const page = ctx.rnd() < 0.25 ? maxPage : ctx.num(1, maxPage)
  const hasMore = page * perPage < total
  const nextCursor = hasMore ? `cur_${ctx.hex(6)}` : null

  const itemCount = Math.min(2, Math.max(1, total - (page - 1) * perPage))
  const items = Array.from({ length: itemCount }, (_, idx) => {
    const seq = (page - 1) * perPage + idx + 1
    if (resource === 'users') {
      const p = ctx.pick(BUYER_PROFILES)
      return {
        id: `usr_${1000 + seq}`,
        name: p.name,
        role: ctx.pick(['admin', 'maintainer', 'member', 'viewer']),
        active: ctx.rnd() < 0.85,
      }
    }
    if (resource === 'invoices') {
      return {
        id: `inv_${2000 + seq}`,
        amount: Number((ctx.num(1200, 45000) / 100).toFixed(2)),
        currency: 'USD',
        paid: ctx.rnd() < 0.8,
      }
    }
    if (resource === 'deployments') {
      return {
        id: `dep_${ctx.hex(6)}`,
        service: ctx.pick(SERVICE_NAMES),
        env: ctx.pick(['staging', 'prod', 'canary']),
        commit: ctx.hex(7),
      }
    }
    return {
      id: `evt_${3000 + seq}`,
      actor: ctx.pick(BUYER_PROFILES).name.toLowerCase().replace(/\s+/g, '.'),
      action: ctx.pick(['stub.updated', 'token.rotated', 'rule.matched', 'project.exported']),
      at: recentIso(ctx.rnd, ctx.now, 10, 86400),
    }
  })

  const body = {
    page,
    per_page: perPage,
    total,
    has_more: hasMore,
    next_cursor: nextCursor,
    items,
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'wide',
    method: 'GET',
    path: `/api/v2/${resource}?page=${page}&per_page=${perPage}`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonCreated(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const kind = ctx.pick(['api-keys', 'webhooks', 'coupons', 'sandboxes'] as const)
  const createdAt = recentIso(ctx.rnd, ctx.now, 1, 600)
  const expiresAt = futureIso(ctx.rnd, createdAt, 14, 90)
  let body: Record<string, unknown>

  if (kind === 'api-keys') {
    body = {
      id: `key_${ctx.hex(8)}`,
      prefix: `smk_live_${ctx.hex(4)}`,
      scopes: ['stubs:read', 'mocks:invoke'],
      created_at: createdAt,
      expires_at: expiresAt,
    }
  } else if (kind === 'webhooks') {
    body = {
      id: `wh_${ctx.hex(8)}`,
      target_url: `https://hooks.internal.dev/${ctx.slug()}`,
      events: ['order.paid', 'refund.settled'],
      enabled: true,
      created_at: createdAt,
    }
  } else if (kind === 'coupons') {
    body = {
      id: `cpn_${ctx.hex(6)}`,
      code: `${ctx.slug().toUpperCase().slice(0, 6)}${ctx.num(10, 30)}`,
      percent_off: ctx.pick([10, 15, 20, 25]),
      created_at: createdAt,
      expires_at: expiresAt,
    }
  } else {
    body = {
      id: `sbx_${ctx.hex(8)}`,
      region: ctx.pick(REGIONS),
      state: 'provisioning',
      ttl_sec: ctx.pick([1800, 3600, 7200]),
      created_at: createdAt,
      expires_at: expiresAt,
    }
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'medium',
    method: 'POST',
    path: `/api/v1/${kind}`,
    status: 201,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonTree(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const isRbac = ctx.rnd() < 0.5
  const path = isRbac ? '/api/v1/rbac/menu' : '/api/v1/org/tree'
  let body: Record<string, unknown>
  if (isRbac) {
    body = {
      role: ctx.pick(['maintainer', 'qa_lead', 'platform_admin']),
      nodes: [
        {
          id: 'n_1',
          key: 'workspace',
          children: [
            { id: 'n_11', key: 'projects:read', leaf: true },
            {
              id: 'n_12',
              key: 'stubs',
              children: [{ id: 'n_121', key: 'stubs:write', leaf: true }],
            },
          ],
        },
        { id: 'n_2', key: 'audit:read', leaf: true },
      ],
    }
  } else {
    const mockTeam = ctx.num(3, 8)
    const qaPlatform = mockTeam + ctx.num(5, 16)
    const coreInfra = ctx.num(10, 30)
    const engTotal = qaPlatform + coreInfra + ctx.num(8, 25)
    body = {
      org_id: `org_${ctx.hex(6)}`,
      root: {
        id: 'dept_01',
        name: 'Engineering',
        headcount: engTotal,
        children: [
          {
            id: 'dept_11',
            name: 'QA Platform',
            headcount: qaPlatform,
            children: [{ id: 'dept_111', name: 'API Mock', headcount: mockTeam }],
          },
          { id: 'dept_12', name: 'Core Infra', headcount: coreInfra },
        ],
      },
    }
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'wide',
    method: 'GET',
    path,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonBatch(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const op = ctx.pick(['sync-inventory', 'dispatch-notify', 'revoke-tokens'] as const)
  const total = ctx.num(12, 160)
  const failed = ctx.rnd() < 0.35 ? 0 : ctx.num(1, Math.min(4, total))
  const succeeded = total - failed
  const errCount = Math.min(failed, 2)
  const usedIndexes = new Set<number>()
  const errors: Array<{ index: number; code: string; reason: string }> = []
  for (let i = 0; i < errCount; i++) {
    let idx = ctx.num(0, total - 1)
    while (usedIndexes.has(idx)) idx = (idx + 1) % total
    usedIndexes.add(idx)
    errors.push({
      index: idx,
      code: ctx.pick(['INVALID_STATE', 'CONFLICT', 'UPSTREAM_TIMEOUT']),
      reason: ctx.pick(['target record locked', 'stale version etag', 'downstream deadline exceeded']),
    })
  }

  const body = {
    job_id: `bat_${ctx.hex(8)}`,
    total,
    succeeded,
    failed,
    errors,
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'medium',
    method: 'POST',
    path: `/api/v1/batch/${op}`,
    status: failed === 0 ? 200 : 207,
    statusTone: failed === 0 ? 'ok' : 'warn',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonHealth(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const modeRoll = ctx.rnd()
  const targetOverall: 'healthy' | 'degraded' | 'unhealthy' =
    modeRoll < 0.65 ? 'healthy' : modeRoll < 0.85 ? 'degraded' : 'unhealthy'

  const comps = ['mysql', 'redis', 'object_store', 'render_pool'] as const
  const checks: Record<string, { state: string; latency_ms: number | null }> = {}
  const chosenDownIdx = targetOverall === 'unhealthy' ? ctx.num(0, comps.length - 1) : -1
  const chosenDegIdx = targetOverall === 'degraded' ? ctx.num(0, comps.length - 1) : -1

  comps.forEach((name, idx) => {
    if (idx === chosenDownIdx) {
      checks[name] = { state: 'down', latency_ms: null }
    } else if (idx === chosenDegIdx) {
      checks[name] = { state: 'degraded', latency_ms: ctx.num(95, 240) }
    } else {
      checks[name] = { state: 'up', latency_ms: ctx.num(1, 16) }
    }
  })

  const status = targetOverall === 'unhealthy' ? 503 : 200
  const statusTone: StarMockStatusTone =
    targetOverall === 'unhealthy' ? 'err' : targetOverall === 'degraded' ? 'warn' : 'ok'

  const body = {
    status: targetOverall,
    region: ctx.pick(REGIONS),
    checked_at: recentIso(ctx.rnd, ctx.now, 0, 15),
    checks,
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'medium',
    method: 'GET',
    path: '/api/v1/health/ready',
    status,
    statusTone,
    ok: targetOverall !== 'unhealthy',
    html: renderJson(body),
  }
}

function buildJsonOauth(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const isToken = ctx.rnd() < 0.55
  const expiresIn = ctx.pick([900, 1800, 3600, 7200] as const)
  const iat = Math.floor(ctx.now.getTime() / 1000) - ctx.num(5, 300)
  const exp = iat + expiresIn
  const profile = ctx.pick(BUYER_PROFILES)
  const sub = profile.name.toLowerCase().replace(/\s+/g, '.')

  const body = isToken
    ? {
        token_type: 'Bearer',
        access_token: `eyJ.${ctx.hex(12)}.${ctx.hex(8)}`,
        scope: 'projects:read stubs:write',
        iat,
        expires_in: expiresIn,
        exp,
      }
    : {
        active: true,
        sub,
        client_id: `cli_${ctx.hex(6)}`,
        scope: 'projects:read mocks:invoke',
        iat,
        exp,
        expires_in: expiresIn,
      }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'medium',
    method: 'POST',
    path: isToken ? '/oauth/token' : '/api/v1/tokens/introspect',
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildJsonError(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const code = ctx.pick([400, 401, 403, 404, 409, 422, 429, 500, 503] as const)
  const reqId = `req_${ctx.hex(8)}`
  let method = 'POST'
  let path = `/api/v1/${ctx.slug()}`
  let body: Record<string, unknown>

  switch (code) {
    case 400: {
      method = 'POST'
      path = '/api/v1/orders'
      body = {
        code: 400,
        error: 'malformed_json_payload',
        message: 'Unexpected token in request body',
        request_id: reqId,
      }
      break
    }
    case 401: {
      method = 'GET'
      path = '/api/v1/projects'
      body = {
        code: 401,
        error: 'token_expired',
        message: 'Bearer access token has expired',
        request_id: reqId,
      }
      break
    }
    case 403: {
      method = 'DELETE'
      const pid = `prj_${ctx.hex(6)}`
      path = `/api/v1/projects/${pid}`
      body = {
        code: 403,
        error: 'insufficient_scope',
        required_scope: 'projects:admin',
        request_id: reqId,
      }
      break
    }
    case 404: {
      method = 'GET'
      const resId = `prj_${ctx.hex(6)}`
      path = `/api/v1/projects/${resId}`
      body = {
        code: 404,
        error: 'resource_not_found',
        resource: 'project',
        resource_id: resId,
        request_id: reqId,
      }
      break
    }
    case 409: {
      method = 'POST'
      path = '/api/v1/projects'
      body = {
        code: 409,
        error: 'conflict',
        conflict: 'code_already_exists',
        message: 'Project code is already registered',
        request_id: reqId,
      }
      break
    }
    case 422: {
      method = 'POST'
      path = '/api/v1/stubs'
      body = {
        code: 422,
        error: 'validation_failed',
        errors: [
          { field: 'status_code', reason: 'must be between 100 and 599' },
          { field: 'delay_min', reason: 'must not exceed delay_max' },
        ],
        request_id: reqId,
      }
      break
    }
    case 429: {
      method = 'GET'
      path = '/api/v2/search'
      const limit = ctx.pick([60, 120, 300])
      body = {
        code: 429,
        error: 'rate_limit_exceeded',
        limit,
        remaining: 0,
        retry_after: ctx.num(5, 45),
        request_id: reqId,
      }
      break
    }
    case 500: {
      method = 'POST'
      path = `/api/v1/payments/${ctx.slug()}`
      body = {
        code: 500,
        error: 'internal_error',
        trace_id: ctx.hex(16),
        retryable: true,
        request_id: reqId,
      }
      break
    }
    default: {
      method = 'POST'
      path = '/api/v1/exports'
      body = {
        code: 503,
        error: 'upstream_unavailable',
        trace_id: ctx.hex(16),
        retryable: true,
        retry_after: ctx.num(3, 20),
        request_id: reqId,
      }
      break
    }
  }

  return {
    fmt: 'JSON',
    tone: 'indigo',
    width: 'medium',
    method,
    path,
    status: code,
    statusTone: code >= 500 ? 'err' : 'warn',
    ok: false,
    html: renderJson(body),
  }
}

function buildXmlDoc(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const variant = ctx.num(0, 2)
  const iso = recentIso(ctx.rnd, ctx.now, 5, 3600)

  if (variant === 0) {
    const evtId = `evt_${ctx.hex(8)}`
    const cc = ctx.pick(['USD', 'EUR', 'CNY'] as const)
    const amt = (ctx.num(1500, 28000) / 100).toFixed(2)
    const html = [
      `${T('<notification')} ${ATTR('id', evtId)} ${ATTR('env', 'staging')}${T('>')}`,
      `  ${T('<event>')}payment.settled${T('</event>')}`,
      `  ${T('<amount')} ${ATTR('currency', cc)}${T('>')}${N(amt)}${T('</amount>')}`,
      `  ${T('<timestamp>')}${escHtml(iso)}${T('</timestamp>')}`,
      `  ${T('<memo>')}${C(`<![CDATA[gateway=${ctx.slug()}&ok=1]]>`)}${T('</memo>')}`,
      `${T('</notification>')}`,
    ].join('\n')
    return {
      fmt: 'XML',
      tone: 'sky',
      width: 'wide',
      method: 'POST',
      path: `/api/v1/callbacks/${ctx.slug()}.xml`,
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  if (variant === 1) {
    const isFault = ctx.rnd() < 0.3
    const ref = `STL-${ctx.num(10000, 99999)}`
    const html = isFault
      ? [
          `${T('<soap:Envelope')} ${ATTR('xmlns:soap', 'http://schemas.xmlsoap.org/soap/envelope/')}${T('>')}`,
          `  ${T('<soap:Body>')}`,
          `    ${T('<soap:Fault>')}`,
          `      ${T('<faultcode>')}soap:Server${T('</faultcode>')}`,
          `      ${T('<faultstring>')}Settlement ledger locked${T('</faultstring>')}`,
          `    ${T('</soap:Fault>')}`,
          `  ${T('</soap:Body>')}`,
          `${T('</soap:Envelope>')}`,
        ].join('\n')
      : [
          `${T('<soap:Envelope')} ${ATTR('xmlns:soap', 'http://schemas.xmlsoap.org/soap/envelope/')}${T('>')}`,
          `  ${T('<soap:Body>')}`,
          `    ${T('<SettleResponse>')}`,
          `      ${T('<ref>')}${escHtml(ref)}${T('</ref>')}`,
          `      ${T('<settledAt>')}${escHtml(iso)}${T('</settledAt>')}`,
          `    ${T('</SettleResponse>')}`,
          `  ${T('</soap:Body>')}`,
          `${T('</soap:Envelope>')}`,
        ].join('\n')
    return {
      fmt: 'XML',
      tone: 'sky',
      width: 'wide',
      method: 'POST',
      path: '/soap/v1/settlement',
      status: isFault ? 500 : 200,
      statusTone: isFault ? 'err' : 'ok',
      ok: !isFault,
      html,
    }
  }

  const ver = `v1.${ctx.num(0, 9)}.${ctx.num(0, 15)}`
  const html = [
    `${T('<entry')} ${ATTR('xmlns', 'http://www.w3.org/2005/Atom')}${T('>')}`,
    `  ${T('<id>')}urn:simmock:rel:${escHtml(ver)}${T('</id>')}`,
    `  ${T('<title>')}Runtime ${escHtml(ver)} rollout${T('</title>')}`,
    `  ${T('<updated>')}${escHtml(iso)}${T('</updated>')}`,
    `  ${T('<summary>')}Zero-downtime stub reload enabled${T('</summary>')}`,
    `${T('</entry>')}`,
  ].join('\n')

  return {
    fmt: 'XML',
    tone: 'sky',
    width: 'wide',
    method: 'GET',
    path: '/feeds/releases.atom',
    status: 200,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildHtmlDoc(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const variant = ctx.num(0, 2)
  if (variant === 0) {
    const code = ctx.hex(10)
    const html = [
      `${T('<section')} ${ATTR('data-state', 'authorized')}${T('>')}`,
      `  ${T('<h3>')}OAuth Callback Accepted${T('</h3>')}`,
      `  ${T('<p>')}Code ${V(code)} verified. You may close this tab.${T('</p>')}`,
      `${T('</section>')}`,
    ].join('\n')
    return {
      fmt: 'HTML',
      tone: 'sky',
      width: 'wide',
      method: 'GET',
      path: `/oauth/callback?code=${code.slice(0, 6)}`,
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  if (variant === 1) {
    const until = futureIso(ctx.rnd, recentIso(ctx.rnd, ctx.now, 0, 10), 1, 1).slice(0, 10)
    const html = [
      `${T('<main')} ${ATTR('class', 'maintenance')}${T('>')}`,
      `  ${T('<h1>')}503 Scheduled Maintenance${T('</h1>')}`,
      `  ${T('<p>')}Read-only mirror active until ${escHtml(until)}.${T('</p>')}`,
      `${T('</main>')}`,
    ].join('\n')
    return {
      fmt: 'HTML',
      tone: 'sky',
      width: 'wide',
      method: 'GET',
      path: '/status',
      status: 503,
      statusTone: 'err',
      ok: false,
      html,
    }
  }

  const rcpId = `rcp_${ctx.hex(6)}`
  const html = [
    `${T('<article')} ${ATTR('class', 'receipt-card')}${T('>')}`,
    `  ${T('<strong>')}Receipt #${escHtml(rcpId)}${T('</strong>')}`,
    `  ${T('<span>')}Status: settled · Region: ${escHtml(ctx.pick(REGIONS))}${T('</span>')}`,
    `${T('</article>')}`,
  ].join('\n')

  return {
    fmt: 'HTML',
    tone: 'sky',
    width: 'wide',
    method: 'GET',
    path: `/api/v1/receipts/${rcpId}.html`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildCsvReport(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const topic = ctx.pick(['billing_summary', 'endpoint_latency', 'sku_inventory'] as const)
  let lines: string[]

  if (topic === 'billing_summary') {
    lines = [
      C('invoice_id,account,currency,total,paid'),
      ...[0, 1, 2].map((i) => {
        const inv = `inv_${2100 + i + ctx.num(1, 50)}`
        const acct = ctx.pick(BUYER_PROFILES).domain
        const cc = ctx.pick(['USD', 'EUR'] as const)
        const total = (ctx.num(2500, 48000) / 100).toFixed(2)
        const paid = ctx.rnd() < 0.8 ? 'true' : 'false'
        return `${escHtml(inv)},${escHtml(acct)},${cc},${N(total)},${B(paid === 'true')}`
      }),
    ]
  } else if (topic === 'endpoint_latency') {
    const routes = ['/api/v1/orders', '/api/v1/users', '/api/v2/search', '/api/v1/tokens']
    lines = [
      C('route,requests,p50_ms,p95_ms,err_rate'),
      ...[0, 1, 2].map((i) => {
        const reqs = ctx.num(800, 24000)
        const p50 = ctx.num(6, 42)
        const p95 = p50 + ctx.num(18, 95)
        const err = (ctx.num(0, 15) / 1000).toFixed(3)
        return `${escHtml(routes[i])},${N(reqs)},${N(p50)},${N(p95)},${N(err)}`
      }),
    ]
  } else {
    lines = [
      C('sku,warehouse,on_hand,reserved'),
      ...[0, 1, 2].map((i) => {
        const item = CATALOG_ITEMS[(i + ctx.num(0, 4)) % CATALOG_ITEMS.length]
        const wh = ctx.pick(['sz-01', 'sh-02', 'fra-01', 'iad-01'])
        const onHand = ctx.num(25, 320)
        const reserved = ctx.num(0, Math.min(40, onHand))
        return `${escHtml(item.sku)},${escHtml(wh)},${N(onHand)},${N(reserved)}`
      }),
    ]
  }

  return {
    fmt: 'CSV',
    tone: 'slate',
    width: 'wide',
    method: 'GET',
    path: `/api/v2/exports/${topic}.csv`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: lines.join('\n'),
  }
}

function buildYamlConfig(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const svc = ctx.pick(SERVICE_NAMES)
  const replicas = ctx.num(2, 8)
  const timeoutMs = ctx.pick([800, 1500, 3000, 5000])
  const rolloutPct = ctx.pick([5, 10, 25, 50, 100])
  const strict = ctx.rnd() < 0.7

  const html = [
    `${YK('service')}: ${V(svc)}`,
    `${YK('region')}: ${V(ctx.pick(REGIONS))}`,
    `${YK('replicas')}: ${N(replicas)}`,
    `${YK('timeout_ms')}: ${N(timeoutMs)}`,
    `${YK('canary')}:`,
    `  ${YK('rollout_pct')}: ${N(rolloutPct)}`,
    `  ${YK('strict_schema')}: ${B(strict)}`,
  ].join('\n')

  return {
    fmt: 'YAML',
    tone: 'slate',
    width: 'medium',
    method: 'GET',
    path: `/api/v1/config/${svc}.yaml`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildTextOps(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const variant = ctx.num(0, 2)
  if (variant === 0) {
    const svc = ctx.pick(SERVICE_NAMES)
    const p50 = ctx.num(4, 22)
    const p95 = p50 + ctx.num(12, 48)
    const p99 = p95 + ctx.num(15, 85)
    const hits = ctx.num(12000, 480000)
    const html = [
      C('# TYPE http_request_duration_ms summary'),
      `${YK('http_requests_total')}{svc=${V(svc)},status=${V('200')}} ${N(hits)}`,
      `${YK('http_request_duration_ms')}{quantile=${V('0.50')}} ${N(p50)}`,
      `${YK('http_request_duration_ms')}{quantile=${V('0.95')}} ${N(p95)}`,
      `${YK('http_request_duration_ms')}{quantile=${V('0.99')}} ${N(p99)}`,
    ].join('\n')
    return {
      fmt: 'TEXT',
      tone: 'slate',
      width: 'wide',
      method: 'GET',
      path: '/metrics',
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  if (variant === 1) {
    const ackId = `ack_${ctx.hex(8)}`
    const ts = recentIso(ctx.rnd, ctx.now, 1, 60)
    const html = [
      C('# plain text webhook ack'),
      `${YK('OK')} accepted=${B(true)} id=${V(ackId)}`,
      `received_at=${escHtml(ts)}`,
    ].join('\n')
    return {
      fmt: 'TEXT',
      tone: 'slate',
      width: 'wide',
      method: 'POST',
      path: '/api/v1/webhooks/ack',
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  const ts1 = recentIso(ctx.rnd, ctx.now, 15, 120)
  const ts2 = recentIso(ctx.rnd, ctx.now, 1, 14)
  const svc = ctx.pick(SERVICE_NAMES)
  const html = [
    `ts=${escHtml(ts1)} level=${T('info')} svc=${V(svc)} status=${N(200)} ms=${N(ctx.num(8, 35))}`,
    `ts=${escHtml(ts2)} level=${T('warn')} svc=${V(svc)} status=${N(429)} retry_after=${N(ctx.num(3, 12))}`,
  ].join('\n')

  return {
    fmt: 'TEXT',
    tone: 'slate',
    width: 'wide',
    method: 'GET',
    path: '/api/v1/logs/tail',
    status: 200,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildHttpHeaders(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const variant = ctx.num(0, 3)
  const reqId = `req_${ctx.hex(8)}`

  if (variant === 0) {
    const sid = `ses_${ctx.hex(6)}`
    const html = [
      `${YK('X-Request-Id')}: ${V(reqId)}`,
      `${YK('Cache-Control')}: ${V('no-store')}`,
      `${YK('X-Session-Revoked')}: ${B(true)}`,
      C('# (empty body)'),
    ].join('\n')
    return {
      fmt: 'HTTP',
      tone: 'slate',
      width: 'compact',
      method: 'DELETE',
      path: `/api/v1/sessions/${sid}`,
      status: 204,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  if (variant === 1) {
    const etag = `W/"${ctx.hex(8)}"`
    const html = [
      `${YK('ETag')}: ${V(etag)}`,
      `${YK('Cache-Control')}: ${V('public, max-age=300')}`,
      `${YK('Last-Modified')}: ${V(ctx.now.toUTCString())}`,
      C('# (empty body)'),
    ].join('\n')
    return {
      fmt: 'HTTP',
      tone: 'slate',
      width: 'compact',
      method: 'GET',
      path: '/api/v1/catalog/snapshot',
      status: 304,
      statusTone: 'info',
      ok: true,
      html,
    }
  }

  if (variant === 2) {
    const bytes = ctx.num(42000, 960000)
    const expId = `exp_${ctx.hex(6)}`
    const html = [
      `${YK('Content-Type')}: ${V('application/zip')}`,
      `${YK('Content-Length')}: ${N(bytes)}`,
      `${YK('Accept-Ranges')}: ${V('bytes')}`,
      C('# (empty body)'),
    ].join('\n')
    return {
      fmt: 'HTTP',
      tone: 'slate',
      width: 'compact',
      method: 'HEAD',
      path: `/api/v1/exports/${expId}.zip`,
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  const html = [
    `${YK('Allow')}: ${V('GET, POST, OPTIONS')}`,
    `${YK('Access-Control-Max-Age')}: ${N(86400)}`,
    `${YK('X-Request-Id')}: ${V(reqId)}`,
    C('# (empty body)'),
  ].join('\n')
  return {
    fmt: 'HTTP',
    tone: 'slate',
    width: 'compact',
    method: 'OPTIONS',
    path: '/api/v1/orders',
    status: 204,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildAssetHit(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const assetId = ctx.num(12, 480)
  const isRedirect = ctx.rnd() < 0.25
  if (isRedirect) {
    const slug = ctx.slug()
    const body = {
      ref: `asset:${assetId}`,
      delivery: 'redirect',
      location: `https://cdn.example.internal/assets/${slug}-${assetId}.png`,
      cache_control: 'max-age=3600',
    }
    return {
      fmt: 'ASSET',
      tone: 'emerald',
      width: 'medium',
      method: 'GET',
      path: `/mock/demo/assets/${slug}`,
      status: 302,
      statusTone: 'info',
      ok: true,
      html: renderJson(body),
    }
  }

  const spec = ctx.pick([
    { file: 'avatar-badge.png', mime: 'image/png', delivery: 'inline', minB: 8400, maxB: 92000 },
    { file: 'hero-preview.webp', mime: 'image/webp', delivery: 'inline', minB: 14000, maxB: 185000 },
    { file: 'statement.pdf', mime: 'application/pdf', delivery: 'inline', minB: 28000, maxB: 420000 },
    { file: 'brand-mark.svg', mime: 'image/svg+xml', delivery: 'inline', minB: 1200, maxB: 9600 },
    { file: 'monthly-ledger.xlsx', mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', delivery: 'attachment', minB: 19000, maxB: 280000 },
  ] as const)

  const body = {
    ref: `asset:${assetId}`,
    filename: spec.file,
    mime: spec.mime,
    size_bytes: ctx.num(spec.minB, spec.maxB),
    delivery: spec.delivery,
  }

  return {
    fmt: 'ASSET',
    tone: 'emerald',
    width: 'medium',
    method: 'GET',
    path: `/mock/demo/files/${spec.file}`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

function buildGqlResp(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const op = ctx.pick(['GetProjectStubs', 'ListDeployments', 'ToggleFeatureFlag'] as const)
  const hasErr = ctx.rnd() < 0.2

  let payload: Record<string, unknown>
  if (hasErr) {
    payload = {
      data: null,
      errors: [
        {
          message: 'Field "secretToken" is restricted in viewer role',
          path: ['project', 'secretToken'],
        },
      ],
    }
  } else if (op === 'GetProjectStubs') {
    payload = {
      data: {
        project: {
          code: ctx.slug(),
          stubCount: ctx.num(6, 48),
          healthy: true,
        },
      },
    }
  } else if (op === 'ListDeployments') {
    payload = {
      data: {
        deployments: {
          totalCount: ctx.num(4, 30),
          edges: [
            { node: { id: `dep_${ctx.hex(6)}`, env: 'staging', ok: true } },
          ],
        },
      },
    }
  } else {
    payload = {
      data: {
        updateFeatureFlag: {
          key: `ff_${ctx.slug()}`,
          enabled: ctx.rnd() < 0.5,
          updatedAt: recentIso(ctx.rnd, ctx.now, 1, 120),
        },
      },
    }
  }

  return {
    fmt: 'GQL',
    tone: 'indigo',
    width: 'wide',
    method: 'POST',
    path: '/graphql',
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: `${C(`# operation: ${op}`)}\n${renderJson(payload)}`,
  }
}

function buildSseStream(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const isAi = ctx.rnd() < 0.55
  if (isAi) {
    const promptTokens = ctx.num(28, 120)
    const completionTokens = ctx.num(16, 84)
    const totalTokens = promptTokens + completionTokens
    const word = ctx.slug()
    const html = [
      C('event: delta'),
      `${YK('data')}: ${RAW_V(JSON.stringify({ index: 0, delta: `Mock ${word} ` }))}`,
      '',
      C('event: delta'),
      `${YK('data')}: ${RAW_V(JSON.stringify({ index: 1, delta: 'ready.' }))}`,
      '',
      C('event: done'),
      `${YK('data')}: ${RAW_V(JSON.stringify({ finish_reason: 'stop', usage: { prompt_tokens: promptTokens, completion_tokens: completionTokens, total_tokens: totalTokens } }))}`,
    ].join('\n')
    return {
      fmt: 'SSE',
      tone: 'violet',
      width: 'wide',
      method: 'POST',
      path: '/api/v1/chat/completions',
      status: 200,
      statusTone: 'ok',
      ok: true,
      html,
    }
  }

  const jobId = `job_${ctx.hex(6)}`
  const p1 = ctx.num(15, 40)
  const p2 = p1 + ctx.num(20, 45)
  const html = [
    C('event: progress'),
    `${YK('id')}: ${N(1)}`,
    `${YK('data')}: ${RAW_V(JSON.stringify({ job_id: jobId, pct: p1, stage: 'extract' }))}`,
    '',
    C('event: progress'),
    `${YK('id')}: ${N(2)}`,
    `${YK('data')}: ${RAW_V(JSON.stringify({ job_id: jobId, pct: p2, stage: 'transform' }))}`,
    '',
    C('event: completed'),
    `${YK('id')}: ${N(3)}`,
    `${YK('data')}: ${RAW_V(JSON.stringify({ job_id: jobId, pct: 100, stage: 'done' }))}`,
  ].join('\n')

  return {
    fmt: 'SSE',
    tone: 'violet',
    width: 'wide',
    method: 'GET',
    path: `/api/v1/jobs/${jobId}/events`,
    status: 200,
    statusTone: 'ok',
    ok: true,
    html,
  }
}

function buildWsFrame(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const channel = ctx.pick(['metrics', 'collab', 'ticker'] as const)
  const seq = ctx.num(100, 999)
  const ts = recentIso(ctx.rnd, ctx.now, 0, 10)
  let frame: Record<string, unknown>

  if (channel === 'metrics') {
    frame = {
      type: 'metric.tick',
      seq,
      ts,
      rps: ctx.num(120, 980),
      err_pct: Number((ctx.num(0, 12) / 10).toFixed(1)),
    }
  } else if (channel === 'collab') {
    frame = {
      type: 'stub.locked',
      seq,
      ts,
      actor: ctx.pick(BUYER_PROFILES).name.toLowerCase().replace(/\s+/g, '.'),
      stub_id: ctx.num(10, 240),
    }
  } else {
    frame = {
      type: 'quote.update',
      seq,
      ts,
      symbol: ctx.pick(['ACME', 'SIMM', 'KUMO']),
      price: Number((ctx.num(4200, 18900) / 100).toFixed(2)),
    }
  }

  return {
    fmt: 'WS',
    tone: 'violet',
    width: 'medium',
    method: 'WS',
    path: `/ws/v1/${channel}`,
    status: 101,
    statusTone: 'info',
    ok: true,
    html: `${C('# 101 Switching Protocols · text frame')}\n${renderJson(frame)}`,
  }
}

function buildJsonRpcResp(ctx: Ctx): Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'> {
  const id = ctx.num(100, 999)
  const isErr = ctx.rnd() < 0.25
  const body = isErr
    ? {
        jsonrpc: '2.0',
        id,
        error: {
          code: ctx.pick([-32601, -32602, -32001]),
          message: ctx.pick(['Method not found', 'Invalid params: missing cursor', 'Stub rate limit reached']),
        },
      }
    : {
        jsonrpc: '2.0',
        id,
        result: {
          method: ctx.pick(['mock.matchStub', 'bank.evalVar', 'health.ping']),
          matched: true,
          latency_ms: ctx.num(3, 45),
        },
      }

  return {
    fmt: 'RPC',
    tone: 'indigo',
    width: 'medium',
    method: 'POST',
    path: '/rpc',
    status: 200,
    statusTone: 'ok',
    ok: true,
    html: renderJson(body),
  }
}

interface ArchetypeDef {
  id: string
  tone: StarMockTone
  weight: number
  build: (ctx: Ctx) => Omit<StarMockPayload, 'archetype' | 'ms' | 'footTag'>
}

const ARCHETYPES: readonly ArchetypeDef[] = [
  // Native SimMock formats (~78% total weight)
  { id: 'json-order', tone: 'indigo', weight: 10, build: buildJsonOrder },
  { id: 'json-page', tone: 'indigo', weight: 10, build: buildJsonPage },
  { id: 'json-created', tone: 'indigo', weight: 8, build: buildJsonCreated },
  { id: 'json-tree', tone: 'indigo', weight: 7, build: buildJsonTree },
  { id: 'json-batch', tone: 'indigo', weight: 8, build: buildJsonBatch },
  { id: 'json-health', tone: 'indigo', weight: 8, build: buildJsonHealth },
  { id: 'json-oauth', tone: 'indigo', weight: 8, build: buildJsonOauth },
  { id: 'json-error', tone: 'indigo', weight: 11, build: buildJsonError },
  { id: 'xml-doc', tone: 'sky', weight: 10, build: buildXmlDoc },
  { id: 'html-doc', tone: 'sky', weight: 9, build: buildHtmlDoc },
  { id: 'csv-report', tone: 'slate', weight: 8, build: buildCsvReport },
  { id: 'yaml-config', tone: 'slate', weight: 7, build: buildYamlConfig },
  { id: 'text-ops', tone: 'slate', weight: 8, build: buildTextOps },
  { id: 'http-headers', tone: 'slate', weight: 9, build: buildHttpHeaders },
  { id: 'asset-hit', tone: 'emerald', weight: 10, build: buildAssetHit },
  // Future-capable ASGI/FastAPI protocols (~22% total weight)
  { id: 'gql-resp', tone: 'indigo', weight: 9, build: buildGqlResp },
  { id: 'sse-stream', tone: 'violet', weight: 9, build: buildSseStream },
  { id: 'ws-frame', tone: 'violet', weight: 9, build: buildWsFrame },
  { id: 'jsonrpc-resp', tone: 'indigo', weight: 9, build: buildJsonRpcResp },
]

function weightedPick(candidates: readonly ArchetypeDef[], rnd: () => number): ArchetypeDef {
  let totalWeight = 0
  for (const item of candidates) totalWeight += item.weight
  let roll = rnd() * totalWeight
  for (const item of candidates) {
    roll -= item.weight
    if (roll <= 0) return item
  }
  return candidates[candidates.length - 1]
}

export function createStarMockSession(initialSeed = createSessionSeed()): StarMockSession {
  let sessionSeed = initialSeed >>> 0
  const recentArchetypes: string[] = []
  const recentTones: StarMockTone[] = []

  const generate = (
    target: StarMockTarget,
    i18n: StarMockI18n,
    opts: StarMockGenerateOptions = {},
  ): StarMockPayload => {
    const now = opts.now ?? new Date()
    const targetSeed = mix32(sessionSeed ^ Math.imul(target.id + 1, 0x9e3779b1))
    const rnd = mulberry32(targetSeed)
    const { ms, footTag } = pickLatency(rnd)
    const pick = <T>(arr: readonly T[]): T => arr[Math.floor(rnd() * arr.length)]
    const num = (min: number, max: number) => min + Math.floor(rnd() * (max - min + 1))
    const hex = (len: number) => {
      let out = ''
      while (out.length < len) out += Math.floor(rnd() * 16).toString(16)
      return out
    }
    const slug = () => pick(SLUG_NOUNS)

    if (target.kind === 'runner') {
      const left = 3 - Math.min(target.taps, 3)
      if (left > 0) {
        return {
          archetype: 'runner-chase',
          fmt: 'CHASE',
          tone: 'amber',
          width: 'compact',
          method: 'GET',
          path: '/api/v1/chase',
          status: 202,
          statusTone: 'info',
          ok: true,
          ms,
          footTag: 'mock hit',
          html: `${C(i18n.escaped)}\n${K('caught')}: ${N(`${target.taps}/3`)},\n${K('hint')}: ${V(left === 1 ? i18n.almost : i18n.remaining(left))}`,
        }
      }
      return {
        archetype: 'runner-achieve',
        fmt: 'CHASE',
        tone: 'amber',
        width: 'medium',
        gold: true,
        achieve: true,
        method: 'GET',
        path: '/api/v1/chase',
        status: 200,
        statusTone: 'ok',
        ok: true,
        ms,
        footTag: 'mock hit',
        html: `${C(i18n.caught)}\n${renderJson({
          title: i18n.title,
          caught_at: formatDateYmd(now),
          req_id: `${slug()}-${num(1000, 9999)}`,
        })}`,
      }
    }

    let pool = ARCHETYPES.filter((a) => !recentArchetypes.includes(a.id))
    if (pool.length === 0) pool = [...ARCHETYPES]
    if (recentTones.length >= 2 && recentTones[recentTones.length - 1] === recentTones[recentTones.length - 2]) {
      const avoidTone = recentTones[recentTones.length - 1]
      const filteredByTone = pool.filter((a) => a.tone !== avoidTone)
      if (filteredByTone.length > 0) pool = filteredByTone
    }

    const chosen = weightedPick(pool, rnd)
    recentArchetypes.push(chosen.id)
    if (recentArchetypes.length > 6) recentArchetypes.shift()
    recentTones.push(chosen.tone)
    if (recentTones.length > 2) recentTones.shift()

    const ctx: Ctx = { rnd, now, ms, footTag, pick, num, hex, slug }
    const built = chosen.build(ctx)

    return {
      ...built,
      archetype: chosen.id,
      ms,
      footTag,
    }
  }

  return {
    get seed() {
      return sessionSeed
    },
    generate,
    reset(nextSeed?: number) {
      sessionSeed = (nextSeed ?? createSessionSeed()) >>> 0
      recentArchetypes.length = 0
      recentTones.length = 0
    },
  }
}
