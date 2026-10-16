import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// FlowDeck 前端工程配置
// - dev：5173 端口，/api 代理到本地 FlowDeck 后端（含 WebSocket）
// - build：产物直接输出到 Python 包静态目录
//   （api/__init__.py 的 _STATIC_DIR = 包根/src/flowdeck/static）
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8655',
        ws: true,
      },
    },
  },
  build: {
    outDir: '../src/flowdeck/static',
    emptyOutDir: true,
    assetsDir: 'assets',
  },
})
