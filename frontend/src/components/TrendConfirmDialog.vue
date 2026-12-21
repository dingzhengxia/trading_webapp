<!-- frontend/src/components/TrendConfirmDialog.vue -->
<!-- 逆势开仓确认 / 冷静触发提示（全局，WS 事件驱动）。
     逆势确认：后端 trend_guard 检出市场趋势（静态列表加权投票）与开仓方向相反
     → 用户二次确认才放行；冷静提示：连续逆势确认达到阈值后端自动打开冷静期
     → 只读告知。 -->
<template>
  <!-- 逆势确认框 -->
  <v-dialog
    :model-value="!!uiStore.trendConfirm"
    max-width="460"
    persistent
    @update:model-value="(v: boolean) => !v && uiStore.dismissTrend()"
  >
    <v-card v-if="uiStore.trendConfirm" class="d-flex flex-column" style="max-height: 85vh">
      <v-card-title class="d-flex align-center flex-shrink-0">
        <v-icon color="warning" class="mr-2">mdi-alert-outline</v-icon>
        逆势开仓提醒
      </v-card-title>
      <v-card-text class="flex-grow-1" style="overflow-y: auto; min-height: 0">
        <p class="mb-3">{{ uiStore.trendConfirm.message }}</p>
        <v-list density="compact" class="pa-0 mb-2">
          <v-list-item
            v-for="(item, i) in uiStore.trendConfirm.items"
            :key="i"
            class="px-2"
          >
            <template #prepend>
              <span class="font-weight-bold">{{ item.coin }}</span>
            </template>
            <template #append>
              <span :class="sideColor(item.side)" class="text-caption mr-3">
                你要{{ item.side_label || sideText(item.side) }}
              </span>
              <span :class="trendColor(item.trend_label)" class="text-caption">
                {{ item.trend_label || '趋势未知' }}
              </span>
            </template>
          </v-list-item>
        </v-list>
        <p class="text-caption text-medium-emphasis">
          当前已确认逆势开仓 {{ uiStore.trendConfirm.streak }}/{{ uiStore.trendConfirm.max }} 次，
          超过 {{ uiStore.trendConfirm.max }} 次将自动进入冷静期。
        </p>
      </v-card-text>
      <v-card-actions class="flex-shrink-0" style="position: sticky; bottom: 0; background: var(--v-theme-surface, #fff)">
        <v-spacer />
        <v-btn variant="text" @click="uiStore.dismissTrend()">取消开仓</v-btn>
        <v-btn color="warning" variant="flat" @click="uiStore.confirmTrend()">仍要开仓</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 冷静触发提示框（只读告知） -->
  <v-dialog
    :model-value="!!uiStore.trendNotice"
    max-width="400"
    persistent
    @update:model-value="(v: boolean) => !v && uiStore.clearTrendNotice()"
  >
    <v-card>
      <v-card-title class="d-flex align-center">
        <v-icon color="info" class="mr-2">mdi-snowflake</v-icon>
        冷静期提醒
      </v-card-title>
      <v-card-text>{{ uiStore.trendNotice }}</v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn color="primary" variant="flat" @click="uiStore.clearTrendNotice()">我知道了</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { useUiStore } from '@/stores/uiStore'

const uiStore = useUiStore()

// 用户配色口径：做多绿 / 做空红（不是传统红涨绿跌）
const sideColor = (side: string) =>
  side === 'buy' ? 'text-success' : 'text-error'
const sideText = (side: string) =>
  side === 'buy' ? '做多' : '做空'
// 市场趋势同口径：多头绿 / 空头红（标签为「市场多头 / 市场空头」）
const trendColor = (label?: string) =>
  label?.includes('多头') ? 'text-success'
    : label?.includes('空头') ? 'text-error'
      : 'text-medium-emphasis'
</script>
