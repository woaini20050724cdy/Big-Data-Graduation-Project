<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

/**
 * 轻量可拖拽分隔条（无第三方依赖）。
 * - side="left"：被调整的面板在左侧，向右拖变大；side="right" 反之。
 * - 支持 pointer 拖动（鼠标/触摸）、双击复位、键盘 ←/→ ±10px（Shift ±40px）、Home/End。
 * - persistKey 非空时自动从 localStorage 恢复宽度并落盘。
 */
const props = withDefaults(defineProps<{
  modelValue?: number
  min?: number
  max?: number
  defaultSize?: number
  side?: 'left' | 'right'
  persistKey?: string
}>(), {
  modelValue: 260,
  min: 180,
  max: 480,
  defaultSize: 260,
  side: 'left',
  persistKey: '',
})

const emit = defineEmits<{ (e: 'update:modelValue', value: number): void }>()

const dragging = ref(false)
let startX = 0
let startSize = 0

const current = computed(() => clamp(props.modelValue ?? props.defaultSize))
const sign = computed(() => (props.side === 'left' ? 1 : -1))

function clamp(v: number): number {
  const n = Math.round(v)
  return Math.min(props.max, Math.max(props.min, Number.isFinite(n) ? n : props.defaultSize))
}

function set(v: number): void {
  emit('update:modelValue', clamp(v))
}

function persist(v: number): void {
  if (!props.persistKey) return
  try {
    localStorage.setItem(props.persistKey, String(v))
  } catch {
    /* 隐私模式等场景忽略 */
  }
}

function onPointerDown(e: PointerEvent): void {
  if (e.button !== 0) return
  dragging.value = true
  startX = e.clientX
  startSize = props.modelValue ?? props.defaultSize
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  document.documentElement.classList.add('resizing')
  e.preventDefault()
}

function onPointerMove(e: PointerEvent): void {
  if (!dragging.value) return
  set(startSize + (e.clientX - startX) * sign.value)
}

function endDrag(e?: PointerEvent): void {
  if (!dragging.value) return
  dragging.value = false
  document.documentElement.classList.remove('resizing')
  if (e) {
    try {
      ;(e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId)
    } catch {
      /* 已释放 */
    }
  }
  persist(props.modelValue ?? props.defaultSize)
}

function reset(): void {
  set(props.defaultSize)
  persist(props.defaultSize)
}

function onKeydown(e: KeyboardEvent): void {
  const step = e.shiftKey ? 40 : 10
  let next = current.value
  if (e.key === 'ArrowLeft') next = current.value - step * sign.value
  else if (e.key === 'ArrowRight') next = current.value + step * sign.value
  else if (e.key === 'Home') next = props.min
  else if (e.key === 'End') next = props.max
  else return
  e.preventDefault()
  set(next)
  persist(next)
}

onMounted(() => {
  if (!props.persistKey) return
  try {
    const raw = localStorage.getItem(props.persistKey)
    if (!raw) return
    const n = Number(raw)
    if (Number.isFinite(n)) {
      const v = clamp(n)
      if (v !== props.modelValue) emit('update:modelValue', v)
    }
  } catch {
    /* ignore */
  }
})

onBeforeUnmount(() => {
  document.documentElement.classList.remove('resizing')
})
</script>

<template>
  <div
    class="splitter"
    :class="{ dragging }"
    role="separator"
    aria-orientation="vertical"
    :aria-valuenow="current"
    :aria-valuemin="min"
    :aria-valuemax="max"
    :aria-label="`调整分栏宽度，当前 ${current} 像素`"
    :title="`拖动调整宽度（双击复位 ${defaultSize}px）`"
    tabindex="0"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="endDrag"
    @pointercancel="endDrag"
    @dblclick="reset"
    @keydown="onKeydown"
  >
    <span class="splitter-line" aria-hidden="true" />
  </div>
</template>

<style scoped>
.splitter {
  position: relative;
  flex: none;
  width: 8px;
  cursor: col-resize;
  touch-action: none;
  display: flex;
  align-items: center;
  justify-content: center;
  outline: none;
  z-index: 2;
  transition: background-color 0.15s;
}
.splitter:hover { background: rgba(20, 108, 148, 0.06); }
.splitter:focus-visible { background: rgba(20, 108, 148, 0.1); }
.splitter-line {
  width: 2px;
  height: 32px;
  border-radius: 2px;
  background: transparent;
  transition: background-color 0.15s, height 0.15s;
}
.splitter:hover .splitter-line,
.splitter:focus-visible .splitter-line,
.splitter.dragging .splitter-line {
  background: var(--brand);
  height: 48px;
}
@media (max-width: 760px) {
  .splitter { display: none; }
}
</style>
