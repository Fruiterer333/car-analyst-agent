import { defineConfig } from 'vitest/config'
export default defineConfig({
  // The lazy canvas renderer and three chart types share one ECharts chunk.
  // Vite has a global threshold; retain its 500 kB warning for all other chunks.
  build: {
    chunkSizeWarningLimit: 550,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (/\/node_modules\/(?:antd\/|@ant-design\/|rc-[^/]+\/)/.test(id))
            return 'antd'
        },
      },
    },
  },
  plugins: [
    {
      name: 'non-chart-chunk-size',
      apply: 'build',
      enforce: 'post',
      generateBundle(_, bundle) {
        for (const file of Object.values(bundle)) {
          if (file.type !== 'chunk' || file.name === 'Interactive') continue
          const size = Buffer.byteLength(file.code) / 1000
          if (size > 500 && size <= 550)
            this.warn(file.fileName + ' exceeds 500 kB')
        }
      },
    },
  ],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': process.env.DEMO_API || 'http://127.0.0.1:8000' },
  },
  test: { environment: 'jsdom', include: ['src/**/*.test.tsx'] },
})
