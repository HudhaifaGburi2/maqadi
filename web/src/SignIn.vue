<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { call } from './api'

const emit = defineEmits<{ done: [] }>()
const number = ref(0)
const link = ref('')
const message = ref('')
let timer = 0

async function begin() {
  message.value = ''
  try {
    const reply = await call<{ number: number; link: string }>('POST', '/login')
    number.value = reply.number
    link.value = reply.link
    clearInterval(timer)
    timer = window.setInterval(check, 2000)
  } catch {
    message.value = 'تعذّر بدء الدخول. تحقق من الاتصال وحاول مرة أخرى.'
  }
}
async function check() {
  try {
    const { state } = await call<{ state: string }>('POST', '/login/check')
    if (state === 'waiting') return
    clearInterval(timer)
    link.value = ''
    if (state === 'done') emit('done')
    else message.value = 'انتهى الطلب. ابدأ من جديد.'
  } catch {
    /* try again in two seconds */
  }
}
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <main class="center">
    <h1>مقاضي</h1>
    <template v-if="link">
      <p>افتح البوت واختر هذا الرقم:</p>
      <p class="number">{{ number }}</p>
      <a class="main" :href="link" target="_blank" rel="noopener">افتح تيليجرام</a>
      <p>بعد اختيار الرقم، ارجع إلى هنا.</p>
    </template>
    <template v-else>
      <p>ادخل بحسابك في تيليجرام، بدون كلمة مرور.</p>
      <button class="main" @click="begin">تسجيل الدخول</button>
    </template>
    <p v-if="message" class="note" role="alert">{{ message }}</p>
  </main>
</template>
