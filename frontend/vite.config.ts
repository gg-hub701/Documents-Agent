import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const apiUrl = new URL(
    env.DOC_AGENT_API_TARGET ||
      env.VITE_API_PROXY_TARGET ||
      'http://127.0.0.1:8000',
  );
  const apiTarget = apiUrl.origin;
  // 后端只接受 Host 端口等于自身端口的请求，代理必须改写 Host。
  const headers = { host: apiUrl.host };

  return {
    base: './',
    plugins: [react()],
    server: {
      proxy: {
        '/api': { target: apiTarget, changeOrigin: true, headers },
        '/health': { target: apiTarget, changeOrigin: true, headers },
      },
    },
  };
});
