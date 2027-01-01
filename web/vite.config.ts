import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

// 由同一个本机进程提供静态文件和 API，无须后台运行 Node。
export default defineConfig({
  plugins: [vue(), tailwindcss()],
  build: { outDir: '../reset_monitor/static', emptyOutDir: true },
})
