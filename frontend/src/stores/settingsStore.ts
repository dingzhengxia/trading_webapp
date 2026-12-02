// frontend/src/stores/settingsStore.ts (完整代码)
import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { UserSettings } from '@/models/types'
import { api } from '@/services/endpoints'
import { useUiStore } from './uiStore'
import { getErrorMessage, getErrorStatus } from '@/utils/errors'

/** 保存失败的统一处理：服务端 detail 原样带给用户 + 写运行日志。 */
function logSaveError(scope: string, error: unknown): string {
  console.error(`Failed to ${scope} settings:`, error)
  // 服务端 detail 必须原样带给用户：只说“保存失败”等于让人去翻日志
  const status = getErrorStatus(error)
  const detail = `${getErrorMessage(error)}${status ? `（HTTP ${status}）` : ''}`
  useUiStore().logStore.addLog({
    message: `配置保存失败：${detail}`,
    level: 'error',
    timestamp: new Date().toLocaleTimeString(),
  })
  return detail
}

const defaultSettings: UserSettings = {
  api_key: '',
  api_secret: '',
  use_testnet: true,
  enable_proxy: false,
  proxy_url: 'http://127.0.0.1:7890',
  leverage: 20,
  total_long_position_value: 1000.0,
  total_short_position_value: 500.0,
  long_coin_list: ['BTC', 'ETH'],
  short_coin_list: ['SOL', 'AVAX'],
  long_custom_weights: {},
  enable_long_trades: true,
  enable_short_trades: true,
  enable_long_sl_tp: true,
  long_stop_loss_percentage: 50.0,
  long_take_profit_percentage: 100.0,
  enable_short_sl_tp: true,
  short_stop_loss_percentage: 80.0,
  short_take_profit_percentage: 150.0,

  // --- 新增 ---
  enable_long_trailing_stop: false,
  long_trailing_stop_callback_rate: 1.0,
  enable_short_trailing_stop: false,
  short_trailing_stop_callback_rate: 1.0,
  // -----------

  open_maker_retries: 5,
  open_order_fill_timeout_seconds: 60,
  close_maker_retries: 3,
  close_order_fill_timeout_seconds: 12,
  unprotected_position_action: 'auto_close',
  close_price_chase_ticks: 1,
  api_max_concurrency: 3,
  api_min_interval_sec: 0.08,
  api_max_retries: 3,
  api_failure_threshold: 5,
  api_circuit_breaker_cooldown_sec: 30,
  api_418_cooldown_sec: 60,
  api_429_base_backoff_sec: 2,
  api_429_max_backoff_sec: 30,
  // 全局开仓冷静期（连亏自动触发）
  trade_cooldown_enabled: false,
  trade_cooldown_minutes: 60,
  trade_cooldown_loss_streak: 2,
  trade_cooldown_until: null,
  trade_cooldown_triggered_by: null,
  // 信号扫描静态币（多页面共用；服务端 user_settings 会覆盖此默认值）
  signal_scan_static_symbols: [],
  rebalance_method: 'multi_factor_weakest',
  rebalance_top_n: 50,
  rebalance_min_volume_usd: 20000000,
  rebalance_abs_momentum_days: 30,
  rebalance_rel_strength_days: 60,
  rebalance_volume_ma_days: 20,
  rebalance_volume_spike_ratio: 3.0,
  rebalance_benchmark_coin: ['BTC'],

  enable_rebalance_filters: true,
  rebalance_rsi_period: 14,
  rebalance_rsi_threshold: 25.0,
  rebalance_short_term_momentum_days: 3,
  rebalance_short_term_momentum_threshold: 15.0,
  rebalance_bollinger_period: 20,
  rebalance_bollinger_std_dev: 2,
  rebalance_bollinger_width_spike_ratio: 2.0,
};

/** 保存后必须按服务端回传值校正的字段：前端无法自行算出正确值。 */
const SERVER_AUTHORITATIVE_FIELDS = [
  'trade_cooldown_enabled',
  'trade_cooldown_minutes',
  'trade_cooldown_until',
  'trade_cooldown_triggered_by',
  'api_key',
  'api_secret',
] as const

export const useSettingsStore = defineStore('settings', () => {
  const settings = ref<UserSettings | null>(null)
  const availableCoins = ref<string[]>([])
  const availableLongCoins = ref<string[]>([])
  const availableShortCoins = ref<string[]>([])
  const loading = ref(true)
  const uiStore = useUiStore()

  async function fetchSettings() {
    if (settings.value === null) {
      loading.value = true
    }

    try {
      // 带时间戳防浏览器/代理缓存：刷新后必须看到服务端最新值
      const response = await api.getSettings<{
        user_settings: Partial<UserSettings>
        available_coins: string[]
        available_long_coins: string[]
        available_short_coins: string[]
      }>()
      const fetchedSettings = {...defaultSettings, ...response.data.user_settings}

      if (settings.value) {
        Object.assign(settings.value, fetchedSettings)
      } else {
        settings.value = fetchedSettings
      }

      availableCoins.value = response.data.available_coins
      availableLongCoins.value = response.data.available_long_coins
      availableShortCoins.value = response.data.available_short_coins
    } catch (error) {
      console.error('Failed to fetch settings:', error)
      uiStore.logStore.addLog({
        message: '获取配置失败，请检查后端服务。',
        level: 'error',
        timestamp: new Date().toLocaleTimeString(),
      })
    } finally {
      loading.value = false
    }
  }

  function updateAvailablePools(longPool: string[], shortPool: string[]) {
    availableLongCoins.value = longPool
    availableShortCoins.value = shortPool
  }

  /**
   * 增量更新若干设置项（后端按 key 合并），并同步内存副本。
   *
   * 直接 POST 而不更新 store 会导致“下次任意页面保存整包设置时把旧值写回”，
   * 因此所有局部设置写入都应走这里。
   *
   * 保存成功后用服务端回传值校正「服务端权威字段」：冷静开关打开时
   * trade_cooldown_until 由服务端时钟计算、密钥回传的是掩码，这些值前端算不出来，
   * 不回写就会出现“明明进了冷静期，页面却没有倒计时”。
   */
  async function patchSettings(
    partial: Partial<UserSettings>,
  ): Promise<{ ok: boolean; detail: string }> {
    if (settings.value) {
      Object.assign(settings.value, partial)
    }
    try {
      const response = await api.patchSettings(partial)
      const returned = (
        response.data as { user_settings?: Record<string, unknown> } | undefined
      )?.user_settings
      if (returned && settings.value) {
        const local = settings.value as unknown as Record<string, unknown>
        for (const key of SERVER_AUTHORITATIVE_FIELDS) {
          if (key in returned) local[key] = returned[key]
        }
      }
      return { ok: true, detail: '' }
    } catch (error) {
      return { ok: false, detail: logSaveError('patch', error) }
    }
  }

  return {
    settings,
    availableCoins,
    availableLongCoins,
    availableShortCoins,
    loading,
    fetchSettings,
    patchSettings,
    updateAvailablePools,
  }
})
