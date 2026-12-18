/**
 * 开仓冷静期的统一守卫（模块级单例）。
 *
 * 冷静期状态来自服务端 settings（trade_cooldown_enabled / trade_cooldown_until /
 * trade_cooldown_triggered_by），进程内所有入口共享同一份判断：
 * - App.vue 全局底栏「开仓」按钮置灰
 * - TradingView 抽屉「开始开仓」按钮置灰（openDisabled / actionHint）
 * - startTrading 发请求前的兜底拦截（防止绕过 UI 直接调用）
 * - SettingsView 的剩余时间提示（复用倒计时，不再各写一份）
 *
 * 铁律：判断以服务端的 until 为准，前端只做展示与「提前拦截」，不自己决定是否
 * 解除（到期解除由后端 30s 巡检负责）。收到 trend_cooldown WS 事件时调用
 * refresh() 主动重取，让按钮即时置灰，不必等 30s tick。
 */
import { computed, ref } from 'vue'
import type { ComputedRef } from 'vue'
import { useSettingsStore } from '@/stores/settingsStore'

const nowTick = ref(Date.now())
let tickTimer: ReturnType<typeof setInterval> | null = null

function ensureTicker(): void {
  if (tickTimer !== null) return
  tickTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 30_000)
}

/** 冷静期是否生效（开关开 + until 未过期）。 */
const isActive: ComputedRef<boolean> = computed(() => {
  const s = useSettingsStore().settings
  const tick = nowTick.value // 显式依赖，保证随 ticker 重算
  if (!s?.trade_cooldown_enabled || !s.trade_cooldown_until) return false
  const until = new Date(s.trade_cooldown_until).getTime()
  if (!Number.isFinite(until)) return false
  return until - tick > 0
})

/** 剩余分钟（向上取整，至少 1）；未激活返回 null。 */
const remainingMinutes: ComputedRef<number | null> = computed(() => {
  if (!isActive.value) return null
  const s = useSettingsStore().settings
  if (!s?.trade_cooldown_until) return null
  const until = new Date(s.trade_cooldown_until).getTime()
  return Math.max(1, Math.ceil((until - nowTick.value) / 60_000))
})

/** 开关仍开着但 until 已过（后端巡检解除前的最多 30s 窗口）。 */
const isExpired: ComputedRef<boolean> = computed(() => {
  const s = useSettingsStore().settings
  const tick = nowTick.value
  if (!s?.trade_cooldown_enabled || !s.trade_cooldown_until) return false
  const until = new Date(s.trade_cooldown_until).getTime()
  if (!Number.isFinite(until)) return false
  return until - tick <= 0
})

/** 触发来源（连亏自动 / 手动），用于文案。 */
const triggeredBy: ComputedRef<'manual' | 'auto' | null> = computed(
  () => useSettingsStore().settings?.trade_cooldown_triggered_by ?? null,
)

/** 统一的拒绝原因文案（按钮 tooltip / snackbar 共用）。 */
const reason: ComputedRef<string> = computed(() => {
  if (!isActive.value) return ''
  const who = triggeredBy.value === 'auto' ? '连亏自动触发' : '手动开启'
  const min = remainingMinutes.value
  return `冷静期中（${who}），剩余约 ${min} 分钟，期间拒绝开新仓`
})

/** 主动重取服务端状态（WS trend_cooldown 事件触发，让按钮即时置灰）。 */
async function refresh(): Promise<void> {
  await useSettingsStore().fetchSettings()
}

export interface UseCooldownGuardReturn {
  isActive: ComputedRef<boolean>
  isExpired: ComputedRef<boolean>
  remainingMinutes: ComputedRef<number | null>
  triggeredBy: ComputedRef<'manual' | 'auto' | null>
  reason: ComputedRef<string>
  refresh: () => Promise<void>
}

/** 开仓冷静期守卫（模块级单例，全应用共享同一份状态与倒计时）。 */
export function useCooldownGuard(): UseCooldownGuardReturn {
  ensureTicker()
  return { isActive, isExpired, remainingMinutes, triggeredBy, reason, refresh }
}
