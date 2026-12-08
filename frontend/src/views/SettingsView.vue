<!-- frontend/src/views/SettingsView.vue (最终版) -->
<template>
  <div>
    <v-row justify="center">
      <v-col cols="12" md="10" lg="8" xl="7">
        <PageSkeleton v-if="settingsStore.loading || !draft" />

        <v-card v-else variant="flat" class="settings-card">
          <v-tabs v-model="activeTab" class="tabs-quiet" grow>
            <v-tab value="general">通用配置</v-tab>
            <v-tab value="coin_pools">币种列表管理</v-tab>
          </v-tabs>

          <v-window v-model="activeTab">
            <v-window-item value="general">
              <v-card-text>
                <SectionHeader icon="mdi-key-variant" title="API 配置" spaced /> 
                <v-row dense>
                  <v-col cols="12"
                    ><v-text-field
                      label="API Key"
                      v-model="draft.api_key"
                      hide-details
                    >
                      <template #append-inner>
                        <HelpTip :text="HELP.settings.apiKey" />
                      </template>
                    </v-text-field></v-col
                  >
                  <v-col cols="12"
                    ><v-text-field
                      label="API Secret"
                      v-model="draft.api_secret"
                      type="password"
                      hide-details
                    >
                      <template #append-inner>
                        <HelpTip :text="HELP.settings.apiSecret" />
                      </template>
                    </v-text-field></v-col
                  >
                  <v-col cols="12"
                    ><v-switch
                      v-model="draft.use_testnet"
                      color="primary"
                      hide-details
                    >
                      <template #label>
                        使用测试网<HelpTip :text="HELP.settings.useTestnet" />
                      </template>
                    </v-switch></v-col
                  >
                  <v-col cols="12"
                    ><v-switch
                      v-model="draft.enable_proxy"
                      color="primary"
                      hide-details
                    >
                      <template #label>
                        使用代理<HelpTip :text="HELP.settings.enableProxy" />
                      </template>
                    </v-switch></v-col
                  >
                  <v-col cols="12"
                    ><v-text-field
                      label="代理地址"
                      v-model="draft.proxy_url"
                      :disabled="!draft.enable_proxy"
                      hide-details
                    >
                      <template #append-inner>
                        <HelpTip :text="HELP.settings.proxyUrl" />
                      </template>
                    </v-text-field></v-col
                  >
                </v-row>

                <SectionHeader icon="mdi-shield-alert" title="风控与执行兜底" spaced />
                <v-row dense>
                  <v-col cols="12" sm="6">
                    <v-select
                      label="裸仓处置（SL/TP 失败时）"
                      v-model="draft.unprotected_position_action"
                      :items="[
                        { title: '自动回收仓位（推荐）', value: 'auto_close' },
                        { title: '仅告警不触碰仓位', value: 'keep_alert' },
                      ]"
                      item-title="title"
                      item-value="value"
                      hide-details
                    >
                      <template #append-inner>
                        <HelpTip :text="HELP.settings.unprotectedAction" />
                      </template>
                    </v-select>
                  </v-col>
                  <NumberField
                    v-model="draft.close_price_chase_ticks"
                    label="平仓让价 tick 数（0=关闭）"
                    min="0"
                    max="10"
                    hint="reduceOnly 平仓单连续 2 轮 0 成交后按 tick 让价重挂"
                    persistent-hint
                    :help="HELP.settings.closeChaseTicks"
                    sm="6"
                  />
                </v-row>

                <!-- 开仓冷静期：打开即拒绝所有开仓，连亏自动触发（trade_cooldown.py） -->
                <SectionHeader icon="mdi-timer-pause" title="开仓冷静期" spaced />
                <v-row dense>
                  <v-col cols="12"
                    ><v-switch
                      v-model="draft.trade_cooldown_enabled"
                      color="warning"
                      hide-details
                      @update:modelValue="persistQuietly"
                    >
                      <template #label>
                        冷静期内拒绝开仓
                        <HelpTip :text="HELP.settings.tradeCooldown" />
                      </template>
                    </v-switch></v-col
                  >
                  <v-col v-if="cooldownRemaining" cols="12">
                    <v-alert
                      type="warning"
                      variant="tonal"
                      density="compact"
                      class="text-caption"
                    >
                      🧊 冷静中，剩余约 {{ cooldownRemaining }} 分钟（{{
                        draft.trade_cooldown_triggered_by === 'auto'
                          ? '连亏自动触发'
                          : '手动打开'
                      }}）
                      <HelpTip :text="HELP.settings.cooldownState" />
                    </v-alert>
                  </v-col>
                  <v-col v-else-if="cooldownExpired" cols="12">
                    <v-alert
                      type="info"
                      variant="tonal"
                      density="compact"
                      class="text-caption"
                    >
                      ⏳ 冷静期已到期，服务端正在自动解除（约 30 秒内开关自动关闭，刷新页面可立即确认）。
                      到期后开仓已不再被拒绝。
                    </v-alert>
                  </v-col>
                  <NumberField
                    v-model="draft.trade_cooldown_minutes"
                    label="冷静时长（分钟）"
                    min="1"
                    max="1440"
                    :help="HELP.settings.tradeCooldownMinutes"
                    cols="6"
                    sm="6"
                  />
                  <NumberField
                    v-model="draft.trade_cooldown_loss_streak"
                    label="连亏次数阈值"
                    min="1"
                    max="10"
                    hint="当日连续 N 次操作亏损自动进入冷静期"
                    persistent-hint
                    :help="HELP.settings.tradeCooldownStreak"
                    cols="6"
                    sm="6"
                  />
                </v-row>

                <SectionHeader icon="mdi-speedometer" title="API 限流（热更新）" spaced />
                <v-row dense>
                  <NumberField
                    v-model="draft.api_max_concurrency"
                    label="最大并发"
                    min="1"
                    max="20"
                    :help="HELP.settings.apiMaxConcurrency"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_min_interval_sec"
                    label="最小间隔(秒)"
                    min="0"
                    max="5"
                    step="0.01"
                    :help="HELP.settings.apiMinInterval"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_max_retries"
                    label="最大重试"
                    min="1"
                    max="10"
                    :help="HELP.settings.apiMaxRetries"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_failure_threshold"
                    label="熔断失败阈值"
                    min="1"
                    max="50"
                    :help="HELP.settings.apiFailureThreshold"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_circuit_breaker_cooldown_sec"
                    label="熔断冷却(秒)"
                    min="1"
                    max="3600"
                    :help="HELP.settings.apiCooldown"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_418_cooldown_sec"
                    label="418 冷却(秒)"
                    min="1"
                    max="3600"
                    :help="HELP.settings.api418Cooldown"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_429_base_backoff_sec"
                    label="429 退避基数(秒)"
                    min="0.2"
                    max="60"
                    step="0.1"
                    :help="HELP.settings.api429Base"
                    cols="6"
                    sm="3"
                  />
                  <NumberField
                    v-model="draft.api_429_max_backoff_sec"
                    label="429 退避上限(秒)"
                    min="0.2"
                    max="600"
                    step="0.1"
                    :help="HELP.settings.api429Max"
                    cols="6"
                    sm="3"
                  />
                </v-row>

                <!-- 信号扫描静态币：多页面共用（钉钉实时推送 / 逆势开仓检查范围），
                     原先在信号页配置抽屉里，现归入设置页统一管理（2026-12-02 用户要求） -->
                <SectionHeader
                  icon="mdi-radar"
                  title="信号扫描"
                  description="静态币始终扫描并在钉钉实时推送，其余按成交额补足 Top N"
                  spaced
                />
                <v-row dense>
                  <v-col cols="12">
                    <SmartSelect
                      v-model="draft.signal_scan_static_symbols"
                      :items="settingsStore.availableCoins"
                      label="静态币种"
                      multiple
                      clearable
                      searchable
                      hint="改完自动保存；同时决定逆势开仓提示的检查范围"
                      :hide-details="false"
                    >
                      <template #append-inner>
                        <HelpTip :text="HELP.signals.staticSymbols" />
                      </template>
                    </SmartSelect>
                  </v-col>
                </v-row>
              </v-card-text>
            </v-window-item>

            <v-window-item value="coin_pools">
              <v-card-text>
                <CoinPoolsManager ref="coinPoolsManagerRef" />
              </v-card-text>
            </v-window-item>
          </v-window>

          <!-- 保存动作进内容区：全局底栏（App.vue）已被开仓/一键平仓占用，
               设置页不再叠加第二个底栏。改动本身走草稿自动保存，这里只是兜底。 -->
          <div class="d-flex align-center ga-2 px-4 pb-4">
            <v-btn color="success" variant="tonal" :loading="saving" @click="persistNow">
              <v-icon left>mdi-content-save</v-icon>
              立即保存
            </v-btn>
            <HelpTip :text="HELP.settings.saveBtn" />
            <span v-if="lastSavedAt" class="text-caption text-medium-emphasis">
              已自动保存 {{ formatClockTime(lastSavedAt) }}
            </span>
          </div>
        </v-card>
      </v-col>
    </v-row>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, onUnmounted } from 'vue'
import { useSettingsStore } from '@/stores/settingsStore'
import { useSnackbarStore } from '@/stores/snackbar'
import { useDraftSettings } from '@/composables/useDraftSettings'
import { formatClockTime } from '@/utils/format'
import CoinPoolsManager from '@/components/CoinPoolsManager.vue'
import PageSkeleton from '@/components/PageSkeleton.vue'
import SectionHeader from '@/components/SectionHeader.vue'
import NumberField from '@/components/NumberField.vue'
import SmartSelect from '@/components/SmartSelect.vue'
import HelpTip from '@/components/HelpTip.vue'
import { HELP } from '@/config/help'

const settingsStore = useSettingsStore()
const activeTab = ref('general')
const coinPoolsManagerRef = ref<InstanceType<typeof CoinPoolsManager> | null>(null)

// 草稿模式：表单只绑 draft，改动经 useDraftSettings 防抖 diff 自动落库，
// 不再依赖用户手动点保存（历史问题：改完不点按钮 → 刷新全丢）。
const { draft, commitDraft, flushDraftSave, lastSavedAt } = useDraftSettings()
const saving = ref(false)

/** 安全开关（冷静期）改动立即落库，不等 1.5s 防抖：开关必须即刻生效。 */
const persistQuietly = async () => {
  if (!draft.value) return
  await commitDraft()
}

/** 通用配置立即保存；币种池 tab 交给自己的保存逻辑。 */
const persistNow = async () => {
  if (activeTab.value === 'coin_pools') {
    coinPoolsManagerRef.value?.savePools()
    return
  }
  if (!draft.value || saving.value) return
  saving.value = true
  const ok = await commitDraft(true)
  saving.value = false
  useSnackbarStore().show({
    message: ok ? '配置已保存' : '保存失败，详见下方提示',
    color: ok ? 'success' : 'error',
    timeout: ok ? 2500 : 6000,
  })
}

// 冷静期剩余分钟：本地 30s 刷新一次（服务端 until 为准，前端只做展示）
const nowTick = ref(Date.now())
let cooldownTimer: number | undefined
const cooldownRemaining = computed<string | null>(() => {
  const s = settingsStore.settings
  const tick = nowTick.value // 显式引用，保证随定时器重算
  if (!s?.trade_cooldown_enabled || !s.trade_cooldown_until) return null
  const leftMin = Math.ceil((new Date(s.trade_cooldown_until).getTime() - tick) / 60000)
  return leftMin > 0 ? String(leftMin) : null
})
// 到期但服务端尚未解除（巡检/刷新前的最多 30s 窗口）：给出明确提示，而不是
// 只剩一个开着却没有倒计时的开关，让人以为冷静期卡死了。
const cooldownExpired = computed<boolean>(() => {
  const s = settingsStore.settings
  const tick = nowTick.value
  if (!s?.trade_cooldown_enabled || !s.trade_cooldown_until) return false
  return new Date(s.trade_cooldown_until).getTime() - tick <= 0
})

onMounted(() => {
  // 每次进入都拉一次服务端最新值：冷静期可能已被“连亏自动触发”打开，
  // 草稿没有未保存改动时 useDraftSettings 会自动重灌成最新值。
  void settingsStore.fetchSettings()
  cooldownTimer = window.setInterval(() => {
    nowTick.value = Date.now()
    // 冷静期到期由服务端自动解除（30s 巡检）：页面必须跟着重拉，
    // 否则开关会永远停在「冷静中」，用户以为没关掉。
    void settingsStore.fetchSettings()
  }, 30000)
})

onBeforeUnmount(() => {
  // 防抖窗口内（1.5s）的修改立刻提交，避免“改完就切页/刷新”丢失
  flushDraftSave()
})

onUnmounted(() => {
  if (cooldownTimer !== undefined) window.clearInterval(cooldownTimer)
})
</script>

<style scoped>
.settings-card {
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 12px;
}
</style>
