// frontend/src/services/websocket.ts (优化心跳后的完整代码)
import { useAuthStore } from '@/stores/authStore'
import { useUiStore } from '@/stores/uiStore'
import { usePositionStore } from '@/stores/positionStore'
import { useCooldownGuard } from '@/composables/useCooldownGuard'

declare global {
  interface Window {
    __WEBSOCKET_SERVICE__: WebSocketService
  }
}

class WebSocketService {
  private ws: WebSocket | null = null
  private isConnecting: boolean = false
  private reconnectTimeoutId?: number
  private reconnectAttempts = 0
  private readonly MAX_RECONNECT_DELAY = 30000

  // REFACTOR: 添加心跳和连接超时相关属性
  private heartbeatIntervalId?: number
  private connectionTimeoutId?: number
  private readonly HEARTBEAT_INTERVAL = 25000 // 25秒发送一次ping
  private readonly CONNECTION_TIMEOUT = this.HEARTBEAT_INTERVAL + 5000 // 30秒没收到任何消息则认为超时

  private getWebSocketUrl(): string {
    // APK 内置包（vite --mode apk）：页面本地加载，WS 必须指向交易服务器
    const apkBase = import.meta.env.VITE_API_BASE
    if (apkBase) {
      const protocol = apkBase.startsWith('https:') ? 'wss:' : 'ws:'
      const host = apkBase.replace(/^https?:\/\//, '').replace(/\/$/, '')
      const authStore = useAuthStore()
      const token = authStore.isAuthenticated ? authStore.accessKey : ''
      const suffix = token ? `?token=${encodeURIComponent(token)}` : ''
      return `${protocol}//${host}/ws${suffix}`
    }
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const host = import.meta.env.DEV ? `${window.location.hostname}:8000` : window.location.host
    // R-P0-5：握手带 ?token=（与 REST 同一把 Access Key）；未认证时不带，由后端 4401 拒绝
    const authStore = useAuthStore()
    const token = authStore.isAuthenticated ? authStore.accessKey : ''
    const suffix = token ? `?token=${encodeURIComponent(token)}` : ''
    return `${protocol}//${host}/ws${suffix}`
  }

  // REFACTOR: 启动心跳和连接检查
  private startHealthChecks() {
    this.stopHealthChecks() // 先确保旧的定时器被清除
    this.heartbeatIntervalId = window.setInterval(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        // 发送JSON格式的心跳包
        this.ws.send(JSON.stringify({ type: 'ping' }))
      }
    }, this.HEARTBEAT_INTERVAL)
    this.resetConnectionTimeout()
  }

  // REFACTOR: 停止所有健康检查相关的定时器
  private stopHealthChecks() {
    clearInterval(this.heartbeatIntervalId)
    clearTimeout(this.connectionTimeoutId)
    this.heartbeatIntervalId = undefined
    this.connectionTimeoutId = undefined
  }

  // REFACTOR: 重置连接超时定时器
  private resetConnectionTimeout() {
    clearTimeout(this.connectionTimeoutId)
    this.connectionTimeoutId = window.setTimeout(() => {
      console.error(
        '[WS] ❌ Connection timeout. No message received in the last 30 seconds. Forcing reconnect.',
      )
      this.ws?.close() // 主动关闭会触发 onclose 中的重连逻辑
    }, this.CONNECTION_TIMEOUT)
  }

  public connect() {
    if (
      this.ws &&
      (this.ws.readyState === WebSocket.CONNECTING || this.ws.readyState === WebSocket.OPEN)
    ) {
      return
    }
    if (this.isConnecting) {
      return
    }

    this.isConnecting = true
    const url = this.getWebSocketUrl()
    console.log(`[WS] Attempting to connect to: ${url}`)
    this.ws = new WebSocket(url)

    this.ws.onopen = () => {
      console.log('[WS] ✅ Connection established.')
      this.isConnecting = false
      this.reconnectAttempts = 0

      const uiStore = useUiStore()
      const positionStore = usePositionStore()
      if (!uiStore.isRunning) {
        uiStore.setStatus('已连接')
      }
      this.startHealthChecks() // 连接成功后启动健康检查

      // 断线期间错过的持仓变更/任务结束事件无法重放，重连后必须做一次全量对账，
      // 否则页面可能继续显示已被平掉的仓位。
      void positionStore.fetchPositions()
      void uiStore.checkInitialStatus()
    }

    this.ws.onmessage = (event) => {
      this.resetConnectionTimeout() // 收到任何消息（包括pong）都说明连接是健康的，重置超时

      const data = JSON.parse(event.data)

      // 忽略后端发来的 pong 消息，它只用于重置超时
      if (data.type === 'pong') {
        return
      }

      const uiStore = useUiStore()
      const positionStore = usePositionStore()

      switch (data.type) {
        case 'log':
          uiStore.logStore.addLog(data.payload)
          break
        case 'status':
          uiStore.setStatus(data.payload.message, data.payload.isRunning)
          break
        case 'progress_update':
          uiStore.updateProgress(data.payload)
          break
        case 'position_closed':
          const { full_symbol, ratio } = data.payload
          if (Math.abs(ratio - 1.0) < 1e-9) {
            positionStore.removePositions([full_symbol])
          } else {
            positionStore.updatePositionContracts(full_symbol, ratio)
          }
          break
        case 'trend_confirm_required':
          // 逆势开仓确认：后端检出日线趋势与开仓方向相反，弹框让用户二次确认
          uiStore.openTrendConfirm(data.payload)
          break
        case 'trend_cooldown':
          // 连续逆势确认达到阈值，后端已自动打开冷静期
          uiStore.showTrendNotice(data.payload?.message || '已自动进入冷静期')
          // 立即重取服务端状态，让全局开仓按钮即时置灰（不必等 30s tick）
          void useCooldownGuard().refresh()
          break
      }
    }

    this.ws.onclose = () => {
      this.stopHealthChecks() // 连接关闭时必须停止所有健康检查
      const uiStore = useUiStore()

      if (!uiStore.isStopping) {
        // 如果不是用户主动停止任务导致的断开
        uiStore.setStatus('已断开')
      }

      this.ws = null
      this.isConnecting = false
      // 指数退避重连：1s → 2s → 4s ... 上限 30s，避免后端重启时刷屏
      const delay = Math.min(1000 * 2 ** this.reconnectAttempts, this.MAX_RECONNECT_DELAY)
      this.reconnectAttempts += 1
      console.warn(`[WS] ❌ Connection closed. Reconnecting in ${delay}ms...`)
      clearTimeout(this.reconnectTimeoutId)
      this.reconnectTimeoutId = window.setTimeout(() => this.connect(), delay)
    }

    this.ws.onerror = (event) => {
      console.error('[WS] ❌ WebSocket Error:', event)
      this.isConnecting = false
      this.ws?.close() // 发生错误时，也尝试关闭以触发 onclose 的重连逻辑
    }
  }

  public disconnect() {
    this.stopHealthChecks()
    clearTimeout(this.reconnectTimeoutId)
    if (this.ws) {
      this.ws.onclose = null // 移除 onclose 处理器以防止重连
      this.ws.close()
      this.ws = null
    }
  }
}

if (!window.__WEBSOCKET_SERVICE__) {
  window.__WEBSOCKET_SERVICE__ = new WebSocketService()
}

export default window.__WEBSOCKET_SERVICE__
