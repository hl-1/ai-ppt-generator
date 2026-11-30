# 生产配置

本目录集中存放生产 Compose、Nginx、镜像构建文件和环境变量模板。
配置含义与完整操作见 [部署说明](../docs/deployment.md)。

在仓库根执行：

```bash
make prod-config
docker compose --env-file deploy/.env.production -f deploy/docker-compose.prod.yml up -d --build
```

首次部署从 `.env.production.example` 复制出 `.env.production` 并填写配置，证书放入
`certs/`。实际环境文件、证书和私钥均由 Git 忽略。

图片预览：原图、360px 缩略图、1600px 预览图及其 `display-v1` 清单保存在同一存储中。
API/worker 复用 `storage_data` 卷中的有界磁盘缓存，`MEDIA_CACHE_MAX_MB` 默认 1024；
缓存可丢弃，COS 中的原图及衍生文件是持久来源。Redis 仅用于后台补齐任务。

启用 CDN 时设置 `MEDIA_CDN_BASE_URL=https://预览域名`，回源到本站并保留
`/api/v1/media/media/` 路径。只缓存该路径成功的 GET/HEAD 响应，遵循响应中的
`Cache-Control` 和 `ETag`，404/5xx 不缓存；其他 API（尤其会话和 SSE）禁止缓存。
当前媒体接口沿用随机不可枚举地址的访问方式，CDN 不需要也不应公开 COS Bucket。
需要严格撤销访问的私密资料，应使用鉴权回源和 CDN 签名 Cookie，并关闭公共浏览器长缓存，
不能仅通过配置 CDN 域名改变访问策略。CDN 域名、证书及访问策略需部署时配置。
