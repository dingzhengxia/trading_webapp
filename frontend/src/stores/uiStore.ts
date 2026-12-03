// frontend/src/stores/uiStore.ts (主题切换版)
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { useLogStore } from './logStore'
import type { RebalancePlan, Position, ProgressState } from '@/models/types'
import { api } from '@/services/endpoints'
import type { EndpointPath } from '@/services/endpoints'
import type { ThemeInstance } from 'vuetify' // 导入 Vuetify 的类型

export type CloseTarget =
  | { type: 'single'; position: Position }
  | { type: 'by_side'; side: 'long' | 'short' | 'all' }
  | { type: 'selected'; positions: Position[] }

// 逆势开仓确认：后端 trend_guard 检出逆势后广播，前端弹框让用户二次确认
export interface TrendConfirmState {
  requestId: string
  message: string
  items: Array<{ coin: string; full_symbol?: string; side: string; side_label?: string; trend_label?: string }>
  streak: number
  max: number
}

export const useUiStore = defineStore('ui', () => {
  const logStore = useLogStore()

  // --- 新增：主题状态 ---
  // 从 localStorage 读取保存的主题，如果没有则默认为 'dark'
  const theme = ref<'dark' | 'light'>(
    (localStorage.getItem('theme') as 'dark' | 'light') || 'dark',
  )
  // --- 修改结束 ---

  const statusMessage = ref('初始化中...')
  const isRunning = ref(false)
  const isStopping = ref(false)

  const progress = ref<ProgressState>({
    success_count: 0,
    failed_count: 0,
    total: 0,
    task_name: '',
    show: false,
    is_final: false,
  })

  const showLogDrawer = ref(false)
  const showRebalanceDialog = ref(false)
  const rebalancePlan = ref<RebalancePlan | null>(null)
  const showCloseDialog = ref(false)
  const closeTarget = ref<CloseTarget | null>(null)
  const showWeightDialog = ref(false)

  // --- 逆势开仓确认 / 冷静触发提示 ---
  const trendConfirm = ref<TrendConfirmState | null>(null)
  const trendNotice = ref('')

  // --- 全局开仓设置抽屉：底栏「开仓」按钮在任意页面都能打开它（App.vue 全局底栏） ---
  const tradingConfigOpen = ref(false)

  // request_id → 原始请求信息：用户确认逆势后按原样重发（加 confirm_against_trend）
  const pendingPayloads = new Map<
    string,
    { endpoint: EndpointPath; payload: object; taskName: string; totalTasks: number }
  >()

  let progressResetTimer: number
  // 停止指令兜底：后端若因交易所请求卡住而未能广播 status(false)，必须恢复按钮可用
  let stopGuardTimer: number | undefined

  const clearStopGuard = () => {
    if (stopGuardTimer !== undefined) {
      clearTimeout(stopGuardTimer)
      stopGuardTimer = undefined
    }
  }

  const statusColor = computed(() => {
    if (isStopping.value) return 'orange'
    if (isRunning.value) return 'warning'
    if (statusMessage.value === '已断开' || statusMessage.value.includes('失败')) return 'error'
    if (statusMessage.value === '已连接' || statusMessage.value === '准备就绪') return 'success'
    return 'info'
  })

  // --- 新增：切换主题的 action ---
  function toggleTheme(vuetifyTheme: ThemeInstance) {
    const newTheme = theme.value === 'dark' ? 'light' : 'dark'
    theme.value = newTheme
    vuetifyTheme.global.name.value = newTheme // 告诉 Vuetify 更新主题
    localStorage.setItem('theme', newTheme) // 保存用户的选择
  }
  // --- 修改结束 ---

  function hideProgress() {
    progress.value.show = false
    progress.value.is_final = false
  }

  // (其他函数保持不变)
  function launchTask(endpoint: EndpointPath, payload: object, taskName: string, totalTasks: number) {
    if (isRunning.value) {
      logStore.addLog({
        message: '已有任务在运行中，请稍后再试。',
        level: 'warning',
        timestamp: new Date().toLocaleTimeString(),
      })
      return
    }
    const requestId = `req-${Date.now()}-${Math.floor(Math.random() * 1e6)}`
    const payloadWithId = { ...payload, request_id: requestId }

    // 留档：逆势确认后需要按原 payload 重发（Map 上限 20，防长时间驻留泄漏）
    pendingPayloads.set(requestId, { endpoint, payload: payloadWithId, taskName, totalTasks })
    if (pendingPayloads.size > 20) {
      const oldest = pendingPayloads.keys().next().value
      if (oldest !== undefined) pendingPayloads.delete(oldest)
    }

    setStatus(`正在提交: ${taskName}...`, true)
    updateProgress({
      success_count: 0,
      failed_count: 0,
      total: totalTasks,
      task_name: taskName,
      is_final: false,
    })
    logStore.addLog({
      message: `[前端] 已发送 '${taskName}' 启动指令 (ID: ${requestId})。`,
      level: 'info',
      timestamp: new Date().toLocaleTimeString(),
    })

    api
      .post<{ message?: string }>(endpoint, payloadWithId)
      .then((response) => {
        console.log('API call successful:', response.data.message)
      })
      .catch((error) => {
        const errorMsg = error.response?.data?.detail || error.message
        logStore.addLog({
          message: `[前端] 任务提交失败: ${errorMsg}`,
          level: 'error',
          timestamp: new Date().toLocaleTimeString(),
        })
        setStatus('任务启动失败', false)
      })
  }

  function setStatus(message: string, running?: boolean) {
    statusMessage.value = message
    if (running !== undefined) {
      isRunning.value = running
    }

    if (running === false) {
      isStopping.value = false
      clearStopGuard()
      if (progress.value.is_final) {
        clearTimeout(progressResetTimer)
        progressResetTimer = window.setTimeout(hideProgress, 3000)
      } else {
        hideProgress()
      }
    }
  }

  function updateProgress(data: Omit<ProgressState, 'show'>) {
    if (isStopping.value) return
    clearTimeout(progressResetTimer)
    progress.value = { ...data, show: true }

    if (data.is_final) {
      clearTimeout(progressResetTimer)
      progressResetTimer = window.setTimeout(hideProgress, 3000)
    }
  }

  function initiateStop() {
    if (!isRunning.value) return
    isStopping.value = true
    statusMessage.value = '正在停止...'
    clearStopGuard()
    // 15s 内未收到后端 "isRunning=false" 就恢复交互，避免停止按钮永久不可用
    stopGuardTimer = window.setTimeout(() => {
      stopGuardTimer = undefined
      if (!isStopping.value) return
      isStopping.value = false
      statusMessage.value = '停止指令未确认，请重试'
      logStore.addLog({
        message: '停止指令在 15 秒内未得到后端确认，已恢复界面交互，请重试或检查后端日志。',
        level: 'warning',
        timestamp: new Date().toLocaleTimeString(),
      })
    }, 15000)
  }

  async function checkInitialStatus(): Promise<boolean> {
    try {
      const response = await api.getStatus<{
        is_running: boolean
        progress?: {
          task_name: string
          success_count: number
          failed_count: number
          total: number
        }
      }>()
      const { is_running, progress: progressData } = response.data

      if (is_running && progressData && typeof progressData.total !== 'undefined') {
        isRunning.value = true
        statusMessage.value = `正在执行: ${progressData.task_name}...`
        progress.value = {
          success_count: progressData.success_count || 0,
          failed_count: progressData.failed_count || 0,
          total: progressData.total || 0,
          task_name: progressData.task_name,
          show: true,
          is_final: false,
        }
        return true
      } else {
        isRunning.value = false
        statusMessage.value = '准备就绪'
        // 后端已无任务：必须把可能卡住的进度条一并收掉。
        // 之前只重置 isRunning，进度条 show 残留为 true —— 任务结束事件若在
        // WS 断线期间错过，重连对账后进度条永远消失不了（只有杀进程重载 JS 才行）。
        progress.value.show = false
        progress.value.is_final = false
      }
    } catch (error) {
      console.error('Initial status check failed:', error)
      statusMessage.value = '状态检查失败'
    }
    return false
  }

  function toggleLogDrawer() {
    showLogDrawer.value = !showLogDrawer.value
  }

  function openCloseDialog(target: CloseTarget) {
    closeTarget.value = target
    showCloseDialog.value = true
  }

  // --- 逆势开仓确认 / 冷静触发提示（WS 事件驱动，见 TrendConfirmDialog）---
  function openTrendConfirm(p: {
    request_id: string
    message: string
    items: TrendConfirmState['items']
    streak: number
    max: number
  }) {
    trendConfirm.value = {
      requestId: p.request_id,
      message: p.message,
      items: p.items || [],
      streak: p.streak || 0,
      max: p.max || 3,
    }
  }

  function confirmTrend() {
    const state = trendConfirm.value
    if (!state) return
    const saved = pendingPayloads.get(state.requestId)
    trendConfirm.value = null
    pendingPayloads.delete(state.requestId)
    if (!saved) {
      logStore.addLog({
        message: '逆势开仓确认失败：找不到原始开仓请求，请重新发起。',
        level: 'warning',
        timestamp: new Date().toLocaleTimeString(),
      })
      setStatus('逆势开仓确认失败', false)
      return
    }
    launchTask(saved.endpoint, { ...saved.payload, confirm_against_trend: true },
      saved.taskName, saved.totalTasks)
  }

  function dismissTrend() {
    const state = trendConfirm.value
    trendConfirm.value = null
    if (state) pendingPayloads.delete(state.requestId)
    setStatus('已取消逆势开仓', false)
  }

  function showTrendNotice(message: string) {
    trendNotice.value = message
  }

  function clearTrendNotice() {
    trendNotice.value = ''
  }


  return {
    logStore,
    theme, // 导出 theme
    statusMessage,
    isRunning,
    isStopping,
    progress,
    showLogDrawer,
    showRebalanceDialog,
    rebalancePlan,
    showCloseDialog,
    closeTarget,
    showWeightDialog,
    trendConfirm,
    trendNotice,
    tradingConfigOpen,
    openTrendConfirm,
    confirmTrend,
    dismissTrend,
    showTrendNotice,
    clearTrendNotice,
    statusColor,
    toggleTheme, // 导出 toggleTheme
    launchTask,
    setStatus,
    updateProgress,
    initiateStop,
    checkInitialStatus,
    toggleLogDrawer,
    openCloseDialog,
  }
})
