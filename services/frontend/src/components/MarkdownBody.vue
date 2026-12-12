<template>
  <div v-if="collapsible">
    <div :id="bodyId" ref="preview" class="markdown-preview" :class="{ 'markdown-preview--clipped': clipped }"
      :style="clipped ? { maxHeight: `${previewHeight}px` } : undefined" @focusin="revealFocused">
      <div ref="body" class="bubble__body" @click="copyCode">
        <template v-for="(segment, index) in renderedSegments" :key="index">
          <div v-if="segment.kind === 'markdown'" class="markdown-segment" v-html="segment.html" />
          <ObservablePlotBlock v-else :code="segment.code" @copy-code="emit('copy-code', $event)" />
        </template>
      </div>
    </div>
    <button v-if="overflows" type="button" class="btn btn--sm btn--outline markdown-toggle"
      :aria-expanded="expanded" :aria-controls="bodyId" @click="expanded = !expanded">
      {{ expanded ? 'Show less' : 'Show more' }}
    </button>
  </div>
  <div v-else class="bubble__body" @click="copyCode">
    <template v-for="(segment, index) in renderedSegments" :key="index">
      <div v-if="segment.kind === 'markdown'" class="markdown-segment" v-html="segment.html" />
      <ObservablePlotBlock v-else :code="segment.code" @copy-code="emit('copy-code', $event)" />
    </template>
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, nextTick, onUnmounted, ref, useId, watch } from 'vue'
import { renderMarkdown, splitMarkdownSegments } from '../markdown'

const ObservablePlotBlock = defineAsyncComponent(() => import('./ObservablePlotBlock.vue'))

const props = defineProps({ text: { type: String, required: true }, collapsible: Boolean })
const emit = defineEmits(['copy-code'])
const renderedSegments = computed(() =>
  splitMarkdownSegments(props.text).map(segment => (
    segment.kind === 'markdown'
      ? { kind: 'markdown', html: renderMarkdown(segment.text) }
      : segment
  ))
)
const bodyId = useId()
const body = ref(null), preview = ref(null)
const expanded = ref(false), overflows = ref(false)
const clipped = computed(() => overflows.value && !expanded.value)

// Observe the uncropped content, not the height changed by the disclosure.
const previewHeight = 320
let observer
watch(body, element => {
  observer?.disconnect()
  if (!element) return
  const measure = () => { overflows.value = element.offsetHeight > previewHeight }
  observer = new ResizeObserver(measure)
  observer.observe(element)
  measure()
}, { flush: 'post' })
onUnmounted(() => observer?.disconnect())

async function revealFocused (event) {
  const target = event.target
  if (!clipped.value || target.getBoundingClientRect().bottom + 2 <= preview.value.getBoundingClientRect().bottom) return
  // Markdown can contain links and code buttons. Never leave keyboard focus clipped.
  expanded.value = true
  await nextTick()
  target.scrollIntoView({ block: 'nearest' })
}

function copyCode (event) {
  const button = event.target.closest('button.code-block__copy')
  if (!button || !event.currentTarget.contains(button)) return
  const code = button.closest('.code-block')?.querySelector('pre code')
  if (code) emit('copy-code', code.textContent)
}
</script>

<style scoped>
.markdown-preview > .bubble__body { display: flow-root; }
.markdown-preview--clipped { overflow: clip; }
.markdown-toggle { margin-top: 8px; }
</style>

<style>
.bubble__body {
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.bubble__body > :first-child { margin-top: 0; }
.bubble__body > :last-child { margin-bottom: 0; }
.bubble__body .markdown-segment > :first-child { margin-top: 0; }
.bubble__body .markdown-segment > :last-child { margin-bottom: 0; }
.bubble__body .markdown-segment + .markdown-segment { margin-top: 8px; }
.bubble__body p { margin: 0 0 var(--space-2); line-height: 1.55; text-wrap: pretty; }
.bubble__body ul,
.bubble__body ol { margin: 0 0 var(--space-2); padding-inline-start: var(--space-4); }
.msg--assistant .bubble__body :is(p, ul, ol, blockquote, h1, h2, h3, h4) { max-inline-size: var(--measure-reading); }
.bubble__body li { margin-bottom: 3px; }

.bubble__body .math-display {
  display: block;
  margin: 8px 0;
  overflow-x: auto;
  white-space: pre-wrap;
}
.bubble__body .katex-display { margin: 4px 0; width: max-content; min-width: 100%; }

.bubble__body h1,
.bubble__body h2,
.bubble__body h3,
.bubble__body h4 {
  margin: var(--space-4) 0 var(--space-2);
  font-weight: 600;
  line-height: 1.35;
  text-wrap: balance;
}
.bubble__body h1 { font-size: calc(var(--chat-font-size) * 1.3); }
.bubble__body h2 { font-size: calc(var(--chat-font-size) * 1.2); }
.bubble__body h3 { font-size: calc(var(--chat-font-size) * 1.1); }
.bubble__body h4 { font-size: var(--chat-font-size); }

.bubble__body code { padding: 1px 5px; border-radius: var(--radius-xs); background: var(--surface-active); }
.bubble__body pre {
  margin: 8px 0;
  padding: 11px 13px;
  border-radius: var(--radius-md);
  background: var(--surface-code);
  color: var(--text);
  overflow-x: auto;
}
.bubble__body pre code { padding: 0; background: none; }
.bubble__body .code-block {
  margin: 8px 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-code);
  color: var(--text);
  overflow: hidden;
}
.bubble__body .code-block__toolbar { display: flex; justify-content: flex-end; padding: 4px 8px; border-bottom: 1px solid var(--border); }
.bubble__body .code-block pre { margin: 0; border-radius: 0; background: none; }
.bubble__body a { color: inherit; text-decoration: underline; text-underline-offset: 2px; }
.msg--assistant .bubble__body a,
.execution-output .bubble__body a { color: var(--accent-hover); }
.bubble__body blockquote { margin: 8px 0; padding-left: 10px; border-left: 2px solid var(--border-strong); color: var(--text-muted); }
.bubble__body .markdown-table { margin: 8px 0; overflow-x: auto; }
.bubble__body table { width: 100%; border-collapse: collapse; font-size: 0.8125rem; overflow-wrap: normal; }
.bubble__body th,
.bubble__body td { padding: 5px 8px; border: 1px solid var(--border); text-align: left; }
</style>
