import { createApp } from 'vue'
import { createPinia } from 'pinia'

// 字体（本地打包，内网无 CDN）
import '@fontsource/chakra-petch/400.css'
import '@fontsource/chakra-petch/500.css'
import '@fontsource/chakra-petch/600.css'
import '@fontsource/chakra-petch/700.css'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/500.css'
import '@fontsource/jetbrains-mono/700.css'

// 设计系统
import './styles/tokens.css'
import './styles/base.css'
import './styles/shared.css'

import App from './App.vue'
import router from './router'
import i18n from './i18n'
import { useThemeStore } from './stores/theme'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
// 挂载前应用持久化主题（<html data-theme>，防闪屏）
useThemeStore().init()
// 初始化界面语言（默认中文，含 <html lang> 同步）
document.documentElement.lang = i18n.global.locale.value

app.use(i18n)
app.use(router)
app.mount('#app')
