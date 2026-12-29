<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { call, telegram, type Settings } from './api'
import { forget, store } from './store'

const emit = defineEmits<{ close: [] }>()
const form = reactive<Settings>({ ...store.state!.settings })
const status = ref('')
const hours = Array.from({ length: 24 }, (_, h) => h)
const sessions = ref<{ id: string; device: string; here: boolean }[]>([])

const when = computed({
  get: () => (form.daily_hour !== null ? 'daily' : String(form.group_minutes)),
  set: (value: string) => {
    if (value === 'daily') form.daily_hour = 17
    else {
      form.daily_hour = null
      form.group_minutes = Number(value)
    }
  },
})
const quiet = computed({
  get: () => form.quiet_start !== null,
  set: (on: boolean) => {
    form.quiet_start = on ? 23 : null
    form.quiet_end = on ? 7 : null
  },
})
const clock = (h: number) => `${h}:00`

async function save() {
  status.value = ''
  try {
    store.state!.settings = await call<Settings>('PUT', '/settings', form)
    status.value = 'تم الحفظ'
  } catch {
    status.value = 'لم يُحفظ. تحقق من الاتصال وحاول مرة أخرى.'
  }
}
async function end(session: { id: string; here: boolean }) {
  try {
    await call('DELETE', `/sessions/${session.id}`)
    if (session.here) {
      forget()
      store.signedOut = true
    }
    sessions.value = sessions.value.filter((s) => s.id !== session.id)
  } catch {
    status.value = 'لم تنتهِ الجلسة. حاول مرة أخرى.'
  }
}
onMounted(async () => {
  try {
    sessions.value = await call('GET', '/sessions')
  } catch {
    /* The rest of the settings still work. */
  }
})
</script>

<template>
  <main>
    <header>
      <h1>الإعدادات</h1>
      <button class="quiet" @click="emit('close')">رجوع إلى القائمة</button>
    </header>

    <form class="settings" @submit.prevent="save">
      <h2>التنبيهات</h2>
      <label>
        متى أصلك
        <select v-model="when">
          <option value="0">فورًا</option>
          <option value="5">مجمّعة كل 5 دقائق</option>
          <option value="15">مجمّعة كل 15 دقيقة</option>
          <option value="30">مجمّعة كل 30 دقيقة</option>
          <option value="60">مجمّعة كل ساعة</option>
          <option value="daily">مرة في اليوم</option>
        </select>
      </label>
      <label v-if="form.daily_hour !== null">
        الساعة
        <select v-model="form.daily_hour">
          <option v-for="h in hours" :key="h" :value="h">{{ clock(h) }}</option>
        </select>
      </label>
      <label>ساعات الهدوء <input v-model="quiet" type="checkbox" /></label>
      <template v-if="quiet">
        <label>
          من
          <select v-model="form.quiet_start">
            <option v-for="h in hours" :key="h" :value="h">{{ clock(h) }}</option>
          </select>
        </label>
        <label>
          إلى
          <select v-model="form.quiet_end">
            <option v-for="h in hours" :key="h" :value="h">{{ clock(h) }}</option>
          </select>
        </label>
      </template>
      <label>العاجل يتجاوز الهدوء <input v-model="form.urgent_ignores_quiet" type="checkbox" /></label>
      <label>إظهار أسماء الأصناف <input v-model="form.show_names" type="checkbox" /></label>
      <label>أخبرني عند الشراء <input v-model="form.tell_bought" type="checkbox" /></label>
      <button class="main">حفظ</button>
      <p v-if="status" role="status">{{ status }}</p>
    </form>

    <section>
      <h2>العائلة</h2>
      <ul class="plain">
        <li v-for="p in store.state!.family" :key="p.id">
          {{ p.name }}<span v-if="p.role === 'owner'" class="tag">صاحب العائلة</span>
        </li>
      </ul>
      <p>للدعوة أو الإزالة، افتح «العائلة» في البوت.</p>
    </section>

    <section v-if="sessions.length">
      <h2>الأجهزة المتصلة</h2>
      <ul class="plain">
        <li v-for="s in sessions" :key="s.id">
          {{ s.device }}<span v-if="s.here" class="tag">هذا الجهاز</span>
          <button class="quiet" @click="end(s)">{{ s.here ? 'تسجيل الخروج' : 'إنهاء' }}</button>
        </li>
      </ul>
    </section>
    <p v-if="telegram" class="hint">لنسخ بياناتك أو حذف حسابك: ‎/privacy في البوت.</p>
  </main>
</template>
