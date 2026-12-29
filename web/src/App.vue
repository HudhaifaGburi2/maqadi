<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { call, telegram, type Duplicate, type Item } from './api'
import Preferences from './Preferences.vue'
import SignIn from './SignIn.vue'
import { mark, store, sync } from './store'

const text = ref('')
const busy = ref(false)
const message = ref('')
const duplicates = ref<Duplicate[]>([])
const showSettings = ref(false)

const items = computed(() => store.state?.items ?? [])
const needed = computed(() => items.value.filter((i) => i.status === 'needed'))
const closed = computed(() =>
  items.value.filter((i) => i.status === 'bought' || i.status === 'unavailable'),
)
const groups = computed(() =>
  Object.entries(store.state?.sections ?? {})
    .map(([key, title]) => ({
      key,
      title,
      items: needed.value.filter((i) => i.section === key),
    }))
    .filter((g) => g.items.length),
)
const waiting = computed(() => Object.keys(store.pending).length)

function tick(item: Item) {
  telegram?.HapticFeedback?.impactOccurred('light')
  mark(item, item.status === 'needed' ? 'bought' : 'needed')
}

async function add() {
  if (!text.value.trim() || busy.value) return
  busy.value = true
  message.value = ''
  try {
    const reply = await call<{ added: Item[]; duplicates: Duplicate[] }>('POST', '/items', {
      text: text.value,
    })
    duplicates.value = reply.duplicates
    if (!reply.added.length && !reply.duplicates.length) {
      message.value = 'لم أجد أصنافًا. جرّب: حليب اثنين، خبز'
    } else {
      text.value = ''
    }
    await sync()
  } catch {
    message.value = 'لم تُضف الأصناف. تحقق من الاتصال وحاول مرة أخرى.'
  } finally {
    busy.value = false
  }
}

async function ask() {
  try {
    const { asked } = await call<{ asked: number }>('POST', '/ask')
    message.value = asked
      ? 'سألنا العائلة. تصلك الأصناف الجديدة فورًا خلال ساعة.'
      : 'لا يوجد أحد في عائلتك بعد.'
  } catch {
    message.value = 'لم يُرسل السؤال. انتظر قليلًا وحاول مرة أخرى.'
  }
}

async function increase(item: Duplicate) {
  try {
    await call('PATCH', `/items/${item.id}`, { add: item.extra })
    duplicates.value = duplicates.value.filter((d) => d !== item)
    await sync()
  } catch {
    message.value = 'لم تتغير الكمية. حاول مرة أخرى.'
  }
}

const refresh = () => {
  if (document.visibilityState === 'visible' && !store.signedOut) void sync()
}
let timer = 0
onMounted(() => {
  void sync()
  timer = window.setInterval(refresh, 15000)
  document.addEventListener('visibilitychange', refresh)
  window.addEventListener('online', refresh)
})
onUnmounted(() => {
  clearInterval(timer)
  document.removeEventListener('visibilitychange', refresh)
  window.removeEventListener('online', refresh)
})
</script>

<template>
  <main v-if="store.noFamily" class="center">
    <h1>لست في عائلة بعد</h1>
    <p>افتح بوت مقاضي في تيليجرام واطلب دعوة من عائلتك.</p>
  </main>
  <main v-else-if="store.signedOut && telegram" class="center">
    <h1>انتهت الجلسة</h1>
    <p>أغلق هذه الشاشة وافتحها من البوت مرة أخرى.</p>
  </main>
  <SignIn v-else-if="store.signedOut" @done="sync" />
  <Preferences v-else-if="showSettings && store.state" @close="showSettings = false" />
  <main v-else-if="store.state">
    <header>
      <div>
        <h1>المقاضي</h1>
        <p aria-live="polite">
          {{ needed.length ? `المتبقي: ${needed.length}` : 'اكتملت القائمة' }}
        </p>
      </div>
      <button class="quiet" @click="showSettings = true">الإعدادات</button>
    </header>

    <button class="ask" @click="ask">أنا في السوق، تحتاجون شيئًا؟</button>

    <p v-if="!store.online" class="offline" role="status">
      لا يوجد اتصال.
      {{ waiting ? `سنرسل ${waiting} من التغييرات عند عودته.` : 'تستطيع التأشير على الأصناف.' }}
    </p>

    <section v-for="group in groups" :key="group.key">
      <h2>{{ group.title }}</h2>
      <ul>
        <li v-for="item in group.items" :key="item.id">
          <button class="item" role="checkbox" aria-checked="false" @click="tick(item)">
            <span class="box" aria-hidden="true" />
            <span class="name">{{ item.label }}</span>
          </button>
          <button
            class="quiet none"
            :aria-label="`${item.name} غير متوفر`"
            @click="mark(item, 'unavailable')"
          >
            غير متوفر
          </button>
        </li>
      </ul>
    </section>

    <p v-if="!items.length" class="empty">
      أرسل تسجيلًا صوتيًا إلى البوت، أو اكتب ما تحتاجه بالأسفل.
    </p>

    <section v-if="closed.length" class="closed">
      <h2>انتهينا منها</h2>
      <ul>
        <li v-for="item in closed" :key="item.id">
          <button class="item" role="checkbox" aria-checked="true" @click="tick(item)">
            <span class="box done" aria-hidden="true">{{ item.status === 'bought' ? '✓' : '–' }}</span>
            <span class="name">{{ item.label }}</span>
            <span v-if="item.status === 'unavailable'" class="tag">غير متوفر</span>
          </button>
        </li>
      </ul>
    </section>

    <form @submit.prevent="add">
      <p v-if="message" class="note" role="alert">{{ message }}</p>
      <p v-for="item in duplicates" :key="item.id" class="note">
        «{{ item.label }}» موجود.
        <button type="button" class="link" @click="increase(item)">زد {{ item.extra }}</button>
      </p>
      <div class="row">
        <input
          v-model="text"
          maxlength="2000"
          aria-label="أصناف جديدة"
          placeholder="حليب اثنين، خبز…"
          enterkeyhint="done"
        />
        <button class="main" :disabled="busy || !text.trim()">{{ busy ? 'لحظة…' : 'أضف' }}</button>
      </div>
    </form>
  </main>
  <main v-else class="center">
    <p>{{ store.online ? 'نفتح القائمة…' : 'لا يوجد اتصال. سنحاول مرة أخرى.' }}</p>
  </main>
</template>
