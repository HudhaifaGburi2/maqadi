import { createApp } from 'vue'
import { connectTelegram, telegram } from './api'
import App from './App.vue'
import './style.css'

await connectTelegram()
createApp(App).mount('#app')
if (!telegram && 'serviceWorker' in navigator && import.meta.env.PROD) {
  void navigator.serviceWorker.register('/sw.js')
}
