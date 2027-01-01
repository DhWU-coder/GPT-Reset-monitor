// 时间戳统一为秒，界面在不同时区的机器上都使用北京时间。
export const labels = {
  scheduled: '时间确定',
  completed: '已宣布重置',
  announced: '重置预告',
  hint: '可能重置',
  cancelled: '延期或取消',
  banked: '重置卡',
  other: '日常动态',
}
export type Analysis = {
  kind: keyof typeof labels
  expected: number | null
  summary: string
  scope: string
  provider: string
}
export type Post = {
  id: string
  at: number
  text: string
  source: string
  verified: number
  analysis: Analysis | null
  retry: number
}
export type Event = {
  id: string
  url: string
  at: number
  inferred?: boolean
  kind: 'banked' | 'completed'
}
// API 列表通常只提供标识符，CLI 还会标出默认模型。
export type ModelOption = { id: string; is_default?: boolean }
export type Settings = {
  // 传输和存储使用整秒，设置表单仅负责分钟换算。
  feed_interval: number
  history_interval: number
  quota_interval: number
  // 保留期的单位为天，0 表示永久保留。
  retention_days: number
  provider: 'codex' | 'api' | 'off'
  codex_model: string
  base_url: string
  api_model: string
  has_api_key: boolean
  has_x_token: boolean
  x_enabled: boolean
  notifications: boolean
  quota: boolean
}
export type Dashboard = {
  history: Event[]
  upcoming: (Analysis & { id: string; at: number }) | null
  latest: Event | null
  quota: {
    windows: { minutes: number; used: number; at: number | null; increased?: number }[]
    credits: number | null
  } | null
  posts: Post[]
  settings: Settings
  storage: {
    post_count: number
    database_bytes: number
    log_bytes: number
    last_cleanup: number | null
  }
  refreshing: boolean
  analyzing: boolean
  checked: number | null
  health: Record<
    string,
    {
      ok?: number
      data_at?: number
      error?: string
      stale?: boolean
      busy?: boolean
      next_at?: number
      retry_at?: number
    }
  >
}
export const clock = () => Math.floor(Date.now() / 1000)
export const local = (at: number) => new Date((at + 8 * 3600) * 1000).toISOString()
export const day = (at: number) => local(at).slice(0, 10)
export const hour = (at: number) => local(at).slice(11, 16)
export const timeOfDay = (at: number) => local(Math.ceil(at)).slice(11, 19)
export const stamp = (at: number) => day(at).slice(5).replace('-', '/') + ' ' + hour(at)
export function elapsed(seconds: number) {
  if (seconds < 60) return '刚刚'
  if (seconds < 3600) return Math.floor(seconds / 60) + ' 分钟前'
  if (seconds < 86400) return Math.floor(seconds / 3600) + ' 小时前'
  return Math.floor(seconds / 86400) + ' 天前'
}
export function countdown(seconds: number) {
  const unit = (n: number) => Math.floor(n).toString().padStart(2, '0')
  return (
    (seconds >= 86400 ? Math.floor(seconds / 86400) + ' 天 ' : '') +
    [(seconds / 3600) % 24, (seconds / 60) % 60, seconds % 60].map(unit).join(':')
  )
}
export const permalink = (id: string) => 'https://x.com/thsottiaux/status/' + id
export async function request<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(
    '/api/' + path,
    body
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Reset-Monitor': '1' },
          body: JSON.stringify(body),
        }
      : {},
  )
  const result = await response.json()
  if (!response.ok)
    throw Error(typeof result.detail === 'string' ? result.detail : '参数有误，请检查填写的内容')
  return result
}
