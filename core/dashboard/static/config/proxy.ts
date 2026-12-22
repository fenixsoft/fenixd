/**
 * 开发期代理：/api、/screenshots、/proto、/files、/uidebug(-assets) 转发到本机 Fenix Harness daemon（默认 8787）。
 * build 产物与 daemon 同源部署，不经过此代理。
 */
// daemon 转发目标单一来源：六条前缀共用，调整端口/地址只改此处
const daemonProxy = {
  target: 'http://127.0.0.1:8787',
  changeOrigin: true,
};

export default {
  dev: {
    '/api/': { ...daemonProxy },
    '/screenshots/': { ...daemonProxy },
    // /proto/<project>/<spec>/... 原型静态伺服（add-proto-dashboard-serving）：
    // 开发期不转发则原型页/批注回流链接落在 devServer 404（code-review item 2b1340d69d47）
    '/proto/': { ...daemonProxy },
    // /files/<project>/<relpath>/... 已注册工作区根直射（add-project-files-serving，
    // static_routes.py）：开发期不转发则工作区文件链接落在 devServer 404
    // （code-review item 5975f8717735）
    '/files/': { ...daemonProxy },
    // /uidebug/<project>/<session>/ wrapper 页与 ~/ 反向代理、/uidebug-assets/annotator.js
    // 资产（add-fenix-ui-debug，static_routes.py）：开发期不转发则界面调试批注
    // wrapper 链接落在 devServer 404（code-review item 993d8551f8f3）
    '/uidebug/': { ...daemonProxy },
    '/uidebug-assets/': { ...daemonProxy },
  },
};
