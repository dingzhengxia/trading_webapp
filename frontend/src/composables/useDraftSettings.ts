/**
 * 设置草稿模式（T11 / ARCH R-P2-4）。
 *
 * 原实现：表单双向直绑 settingsStore.settings + 3 个深 watch（自动保存 /
 * 排序 / 收起），store 同时充当「服务端数据」与「编辑缓冲」两个角色。
 * 草稿模式：
 * - `draft` = 深拷贝(settings)，表单只单向绑定 draft；
 * - `hydrated` 作为渲染闸门（settings 未灌入前不渲染表单）；
 * - 保存时与基线做 diff，只提交被改动的键（沿用原空值/NaN 过滤口径）；
 * - 服务端 settings 外部变化且当前无未保存编辑时自动重灌草稿。
 *
 * 模块级单例：ControlPanel 在 ConfigDrawer 的 general / rebalance 两个插槽
 * 各挂一个实例，两实例共享同一份草稿（与原先共享 settingsStore.settings 的
 * 语义一致）；内部 watcher 只注册一次，不随组件卸载反复创建。
 */
import { computed, ref, watch } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import type { UserSettings } from '@/models/types'
import { useSettingsStore } from '@/stores/settingsStore'
import { useSnackbarStore } from '@/stores/snackbar'
import { debounce } from '@/utils/debounce'
import { getErrorMessage } from '@/utils/errors'

const draft: Ref<UserSettings | null> = ref(null)
const baselineJson = ref('')

/**
 * 最近一次保存成功的时间戳（ms）。模块级共享：ControlPanel 的“已保存 hh:mm:ss”
 * 与抽屉动作区的保存状态提示读同一个值，不再各自记一份。
 */
export const lastSavedAt = ref<number | null>(null)

/** 服务端 settings 已灌入草稿，表单可以渲染 */
const hydrated: ComputedRef<boolean> = computed(() => draft.value !== null)

/** 草稿与基线是否存在未保存差异 */
const isDirty: ComputedRef<boolean> = computed(
  () => draft.value !== null && JSON.stringify(draft.value) !== baselineJson.value,
)

let watchersReady = false
/** 正在进行的保存任务：并发调用等待它，而不是直接失败（见 commitDraft）。 */
let commitInFlight: Promise<boolean> | null = null
let autoSave: ReturnType<typeof debounce> | null = null

const deepClone = (value: UserSettings): UserSettings => JSON.parse(JSON.stringify(value))

function hydrateFromSnapshot(snapshot: string): void {
  baselineJson.value = snapshot
  draft.value = deepClone(JSON.parse(snapshot) as UserSettings)
}

/** 与基线 diff 出被改动的键（沿用原整包保存的空值/NaN 过滤口径） */
function diffKeys(): Record<string, unknown> {
  if (!draft.value) return {}
  const current = draft.value as unknown as Record<string, unknown>
  let base: Record<string, unknown> = {}
  try {
    base = JSON.parse(baselineJson.value || '{}') as Record<string, unknown>
  } catch {
    base = {}
  }
  const changed: Record<string, unknown> = {}
  for (const key of Object.keys(current)) {
    if (JSON.stringify(current[key]) !== JSON.stringify(base[key])) {
      changed[key] = current[key]
    }
  }
  // 空字符串/空值/NaN 不提交：，
  // 这些键保持服务端旧值（例如清空输入框不应把非法值写进配置）
  const payload: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(changed)) {
    if (value === '' || value === null || value === undefined) continue
    if (typeof value === 'number' && !Number.isFinite(value)) continue
    payload[key] = value
  }
  return payload
}

/**
 * 把草稿差异提交到后端（经 settingsStore.patchSettings 的 {ok, detail} 语义）。
 * @param force true=不做 dirty 检查直接提交（手动「保存」按钮）
 * @param alwaysInclude 即使与基线相同也一并提交的键。用于「权重必须和币种清单
 *   在同一次请求里落定」：只改权重时也把 long_coin_list 带上，服务端才知道
 *   这份权重是给哪个清单配的，不会拿上一次的清单去套。
 * @returns 是否提交成功（无差异视为成功）
 */
export async function commitDraft(force = false, alwaysInclude: string[] = []): Promise<boolean> {
  if (!draft.value) return false
  // 已有一笔保存在进行中：等待它完成并复用其结果，而不是直接返回 false。
  // 2026-12-11 App 端 bug：切换开关后立即点开仓，1.5s 防抖自动保存正在飞，
  // 旧实现直接 false → ensureSaved 判定失败 → 开仓动作被静默取消、请求没发出，
  // 界面还停在「未保存」。等这次保存落地即可消除竞态（PC 端快，很少撞上）。
  if (commitInFlight) return commitInFlight

  const task = (async () => {
    if (!force && !isDirty.value) {
      // 无差异也是一次“保存成功”（服务端状态已与草稿一致），同样要刷新时间戳，
      // 否则动作链路（先提交再开仓）后界面仍显示上一次的旧时间
      lastSavedAt.value = Date.now()
      return true
    }

    const store = useSettingsStore()
    const payload = diffKeys()
    const snapshot = draft.value as unknown as Record<string, unknown>
    for (const key of alwaysInclude) {
      if (snapshot[key] !== undefined) payload[key] = snapshot[key]
    }
    let ok = true
    try {
      if (Object.keys(payload).length > 0) {
        const result = await store.patchSettings(payload as Partial<UserSettings>)
        ok = result.ok
        if (!ok) {
          useSnackbarStore().show({
            // 服务端原因（例如“open_maker_retries 超出允许范围 [0,10]”）必须原样展示
            message: `保存失败：${result.detail}`,
            color: 'error',
            timeout: 8000,
          })
        }
      }
    } catch (error) {
      ok = false
      useSnackbarStore().show({
        message: `保存失败：${getErrorMessage(error)}`,
        color: 'error',
        timeout: 8000,
      })
    }
    if (ok) {
      baselineJson.value = JSON.stringify(draft.value)
      lastSavedAt.value = Date.now()
    }
    return ok
  })()

  commitInFlight = task
  try {
    return await task
  } finally {
    // 只允许属于自己的那次任务清标志，避免晚到的调用误清新任务的 in-flight
    if (commitInFlight === task) commitInFlight = null
  }
}

function ensureWatchers(): void {
  if (watchersReady) return
  watchersReady = true
  const store = useSettingsStore()

  // 服务端 settings 变化且当前没有未保存草稿 → 重灌（首次灌入也在这里完成）。
  // 有未保存编辑时绝不重灌，避免把用户正在输入的内容覆盖掉。
  watch(
    () => store.settings,
    () => {
      if (!store.settings) return
      const snapshot = JSON.stringify(store.settings)
      if (draft.value === null || !isDirty.value) {
        hydrateFromSnapshot(snapshot)
      }
    },
    { deep: true, immediate: true },
  )

  // 草稿被编辑 → 防抖 diff 提交（替代原深 watch settingsStore.settings 自动保存）
  autoSave = debounce(() => {
    void commitDraft()
  }, 1500)
  watch(
    draft,
    () => {
      if (isDirty.value && autoSave) autoSave()
    },
    { deep: true },
  )
}

export interface UseDraftSettingsReturn {
  draft: Ref<UserSettings | null>
  hydrated: ComputedRef<boolean>
  isDirty: ComputedRef<boolean>
  /** 最近一次保存成功的时间戳（ms），未保存成功过为 null */
  lastSavedAt: Ref<number | null>
  /** 手动提交（force=true 时忽略 dirty 检查） */
  commitDraft: typeof commitDraft
  /** 立即提交尚在防抖窗口内的编辑（组件卸载前调用，避免“改完就切页”丢失） */
  flushDraftSave: () => void
}

/**
 * 设置草稿模式入口。多实例共享同一份模块级草稿；内部 watcher 只注册一次。
 *
 * 动作链路（开仓 / 校准）直接 `await commitDraft()` 即可：它现在会等待正在进行的
 * 防抖自动保存完成并复用其结果（2026-12-11 修复了此前 in-flight 直接返回 false、
 * 导致「改完开关立即开仓」时开仓被静默取消的 bug）。diff 基于 draft 与基线，
 * 防抖窗口内的编辑本来就在 draft 里，一次提交全覆盖。
 */
export function useDraftSettings(): UseDraftSettingsReturn {
  ensureWatchers()
  return {
    draft,
    hydrated,
    isDirty,
    lastSavedAt,
    commitDraft,
    flushDraftSave: () => autoSave?.flush(),
  }
}
