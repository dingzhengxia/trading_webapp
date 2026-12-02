// frontend/src/composables/usePullToRefresh.ts
// 顶部下拉刷新（手机手势）：在滚动容器处于顶部时下拉超过阈值触发回调。
//
// 为什么不直接 reload WebView：交易页只要最新仓位/盈亏，整页刷新会闪屏
// 并打断正在展开的卡片；这里只调一次数据刷新，体验与原生 App 一致。
//
// 滚动容器兼容：Vuetify 默认窗口滚动（document.scrollingElement），
// 某些布局下是祖先里的 overflow 容器（v-main--scrollable 等）——
// 每次手势重新探测，任何一个滚动位置 > 0 就说明不在顶部，不触发。
import { ref, onBeforeUnmount, type Ref } from 'vue'

export function usePullToRefresh(
  root: Ref<HTMLElement | null>,
  onRefresh: () => Promise<void> | void,
  threshold = 72,
) {
  /** 当前下拉距离（px，已做阻尼），驱动指示器 */
  const distance = ref(0)
  /** 刷新进行中 */
  const refreshing = ref(false)

  let startY = 0
  let startX = 0
  let tracking = false

  /** 是否处于滚动顶部：窗口与祖先滚动容器全部 scrollTop==0 才算 */
  function atScrollTop(): boolean {
    const se = document.scrollingElement
    if (se && se.scrollTop > 0) return false
    let el: HTMLElement | null = root.value
    while (el && el !== document.body) {
      if (el.scrollHeight > el.clientHeight + 2 && el.scrollTop > 0) return false
      el = el.parentElement
    }
    return true
  }

  function onTouchStart(e: TouchEvent) {
    if (refreshing.value) return
    startY = e.touches[0].clientY
    startX = e.touches[0].clientX
    tracking = atScrollTop()
    distance.value = 0
  }

  function onTouchMove(e: TouchEvent) {
    if (!tracking || refreshing.value) return
    if (!atScrollTop()) {
      // 手势中途页面滚起来了（例如多指或惯性），取消追踪
      tracking = false
      distance.value = 0
      return
    }
    const dy = e.touches[0].clientY - startY
    const dx = e.touches[0].clientX - startX
    if (dy <= 0 || Math.abs(dx) > Math.abs(dy)) {
      distance.value = 0
      return
    }
    // 阻尼：手指拉 100px 指示器只走 40px，松手前最多 100
    distance.value = Math.min(dy * 0.4, 100)
    // 已在下拉且页面在顶部，阻止页面自身滚动（需要非 passive 监听）
    if (distance.value > 0) e.preventDefault()
  }

  async function onTouchEnd() {
    if (!tracking) return
    tracking = false
    if (distance.value >= threshold && !refreshing.value) {
      refreshing.value = true
      distance.value = 0
      try {
        await onRefresh()
      } finally {
        // 短暂停留让「刷新完成」可感知，然后收起
        setTimeout(() => {
          refreshing.value = false
        }, 400)
      }
    } else {
      distance.value = 0
    }
  }

  // touchmove 必须 non-passive 才能 preventDefault
  function bind(el: HTMLElement) {
    el.addEventListener('touchstart', onTouchStart, { passive: true })
    el.addEventListener('touchmove', onTouchMove, { passive: false })
    el.addEventListener('touchend', onTouchEnd, { passive: true })
    el.addEventListener('touchcancel', onTouchEnd, { passive: true })
  }
  function unbind(el: HTMLElement) {
    el.removeEventListener('touchstart', onTouchStart)
    el.removeEventListener('touchmove', onTouchMove)
    el.removeEventListener('touchend', onTouchEnd)
    el.removeEventListener('touchcancel', onTouchEnd)
  }

  /** 模板 ref 回调：直接绑定到根元素 */
  function setRoot(el: unknown) {
    if (root.value instanceof HTMLElement) unbind(root.value)
    root.value = el instanceof HTMLElement ? el : null
    if (root.value) bind(root.value)
  }

  onBeforeUnmount(() => {
    if (root.value instanceof HTMLElement) unbind(root.value)
  })

  return { setRoot, distance, refreshing, threshold }
}
