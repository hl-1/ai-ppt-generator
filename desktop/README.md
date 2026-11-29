# macOS 桌面预览

Apple Silicon 自用版；当前构建在 macOS 26.6 arm64 验证。Electron 45.5.0、Forge 8.0.1、系统 hdiutil、PyInstaller 6.17.0。最低系统配置为 macOS 14，尚未在该版本实机验收。

打包 App 的原生 UI 已验证：选目录、授权、文本预览、删除确认、可恢复删除、原位置恢复、另存恢复副本及重启后的记录保留。原文件与副本逐字节一致，测试仅使用独立临时目录与 profile，结束后已清理。桌面登录后的生成流程仍待使用现有账号验证。

## 启动与构建

| 操作 | 在项目根目录执行 | 前提 |
| --- | --- | --- |
| 安装桌面依赖 | `npm ci --prefix desktop` | Node.js 22、已有后端虚拟环境 |
| 使用内置界面 | `make build-web && make desktop` | 本机 API/Worker 已启动 |
| 热更新开发 | `make desktop-dev` | 现有前端 `http://localhost:39173` 已启动 |
| 构建 App 与 DMG | `make desktop-package` | 自动构建界面、导出 API 白名单并冻结 Python 宿主 |
| 本地执行回归 | `make test-desktop` | macOS APFS；仅操作 pytest 临时目录 |
| 后端交接回归 | `backend/.venv/bin/python scripts/test_local.py tests/test_desktop.py -q` | 复用项目 PostgreSQL、共享 Redis，创建并清理独立测试资源 |

输出：`desktop/out/AI 工作台-darwin-arm64/AI 工作台.app`、`desktop/out/make/` 下的 DMG。安装包包含 Python 文件宿主，使用者无需安装 Python、Node 或数据库。

默认连接 `http://127.0.0.1:39800`。桌面应用不启动后端或中间件；开发服务继续由项目原有脚本管理。已有账号正常登录后可生成；断网和未登录时可从登录页或应用菜单进入“本地文件与恢复”。浏览器登录与桌面登录相互独立。

开发或预览包可用 `AIPPT_DESKTOP_PROFILE=/absolute/temp/path` 隔离验收数据。仅开发运行可用 `AIPPT_DESKTOP_SERVICE` 更换服务，地址需符合 HTTPS 或既定本机 API 规则。

## 使用边界

- 原生选目录，默认只读；保存新文件和移入恢复区分别授权。写入仅开放本机 APFS，每个普通文件上限 20 MiB。
- 单文件可恢复删除、原位置恢复、另存恢复副本；重名保留已有文件。原位置恢复验证权限、时间与扩展属性；恢复到其他位置目前只恢复文件内容。
- 图片、文本使用短期本地预览地址；PDF 使用隔离 iframe，具体 PDF 兼容性仍需补充实机验收。Office 继续使用在线工作台。
- 在线任务仅提出保存或删除建议；目录和实际目标由本机原生确认。回执断线后补发，文件操作不重放。该首版完成一个有界本地操作回合，下一轮通过正常对话继续。
- 本机授权和 outbox 按服务及账号隔离；设备级恢复记录离线可见。退出登录保留备份，恢复要求重新确认目录权限。
- 授权、意图、事件及回执存于应用数据目录的 `files/local.sqlite3`；独立备份位于 `files/backups/`。不要手动删除数据库、恢复区或备份。未知 schema 会拒绝写入并保留原数据。
- 云端交接使用现有文档任务 JSON 字段，不新增远程数据库或迁移。旧的服务端本地磁盘接口在桌面传输层禁用。

## 发布构建

默认产物为未经过 Developer ID 签名及公证的自用预览。正式发布需提供：

| 环境变量 | 用途 |
| --- | --- |
| `AIPPT_RELEASE_ORIGIN` | 已部署的 HTTPS API 来源；构建时写入包内配置 |
| `AIPPT_SIGN_IDENTITY` | 本机 Keychain 内的 Developer ID Application 身份 |
| `AIPPT_APPLE_API_KEY` | App Store Connect API 私钥文件路径 |
| `AIPPT_APPLE_API_KEY_ID` / `AIPPT_APPLE_API_ISSUER` | 公证凭据标识 |

设置发布来源后缺少任何签名或公证配置均拒绝构建。需另行完成签名后 helper/TCC/沙箱、最低 macOS、干净设备安装、断网恢复及 Gatekeeper 验收。当前预览测试不能替代这些发布验收。
