import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    setupFiles: ['./tests/setup.ts'],
    clearMocks: true,
    // Parallel workers get OOM-killed on modest dev machines; run files
    // sequentially. In Vitest 4 the previous `poolOptions.forks.singleFork`
    // shape was removed — use the top-level `fileParallelism` flag instead.
    pool: 'forks',
    fileParallelism: false,
  },
});
