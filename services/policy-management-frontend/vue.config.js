// The API base URLs are relative (/api/...) so that the app works behind the
// web-gateway. In local development the dev server forwards /api to a running
// gateway (override with DEV_GATEWAY_URL), or set VUE_APP_POLICY_MANAGEMENT_BACKEND
// to an absolute URL such as http://localhost:8090.
module.exports = {
  runtimeCompiler: true,
  devServer: {
    host: 'localhost',
    port: 3010,
    proxy: {
      '/api': {
        target: process.env.DEV_GATEWAY_URL || 'http://localhost:8000',
        changeOrigin: true,
        ws: true
      }
    }
  }
}
